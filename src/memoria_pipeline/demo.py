"""Demonstração pública (`serve --demo`): sem chave, sem custo e com uma sessão isolada por visitante.

As respostas dos agentes são roteirizadas, mas passam pelo mesmo grafo, pelos mesmos validadores e pelo mesmo
compilador de uma execução real. O primeiro rascunho dos fatos traz de propósito um trecho que não existe no dossiê,
para o visitante ver o validador reprovar e o agente corrigir.

Como o endereço é aberto, o servidor não aceita execuções novas (cada visitante recebe a mesma, pronta), ninguém vê as
notas de ninguém e há teto de sessões, de sessões novas por minuto, de ações por sessão e de tamanho de requisição.
"""

from __future__ import annotations

import json
import secrets
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response

from . import evals
from .adapters import Registry, stub_registry
from .agents import CenasAgent, FatosAgent, MontagemAdapter, RoteiroAgent
from .api import create_app
from .llm import FakeProvider
from .runner import Runner
from .validators import FatosRules

SLUG = "viacao-exemplo"
TEMA = "Viação Exemplo (empresa inventada)"
COOKIE = "mp_demo"
MODEL = "roteirizado"  # fora da tabela de preços: nenhum valor em dólar aparece como se fosse gasto

PIXEL = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fe"
    "dccc59e70000000049454e44ae426082"
)


def prepare_video(video: Path) -> None:
    """Entradas que numa execução real viriam de passos manuais: dossiê, tempos da narração e manifesto de imagens."""
    (video / "pesquisa").mkdir(parents=True, exist_ok=True)
    (video / "pesquisa" / "dossie.md").write_text(evals.DOSSIE, encoding="utf-8")
    audio = video / "capitulos" / "01" / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    t = evals.timing()
    (audio / "timing.json").write_text(
        json.dumps(
            {"duracao": t.duracao, "palavras": [w.model_dump() for w in t.palavras]}, ensure_ascii=False
        ),
        encoding="utf-8",
    )
    # Imagens de mentira (PNG de 1 pixel): o manifesto é o que o agente de cenas e os validadores enxergam.
    images = video / "imagens"
    images.mkdir(parents=True, exist_ok=True)
    for a in evals.ASSETS.values():
        (images / a.file).write_bytes(PIXEL)
    (images / "manifest.json").write_text(
        json.dumps(
            [{"id": a.id, "kind": a.kind, "file": a.file, "credit": a.credit} for a in evals.ASSETS.values()],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def scripted_registry(show_correction: bool = False) -> Registry:
    """Agentes reais com respostas roteirizadas; os demais estágios são de mentira.

    Regras de tamanho reduzidas: o roteiro de exemplo tem 1 minuto, não 15. Os validadores são os mesmos.
    """
    fatos = f"<fatos>\n{evals.FATOS}\n</fatos>"
    invented = fatos.replace("«O valor não foi divulgado»", "«A venda saiu por 40 milhões»")
    roteiro = f"<titulo>{evals.TITULO}</titulo>\n<roteiro>\n{evals.ROTEIRO}\n</roteiro>"
    cenas = f"<cenas>{json.dumps(evals.cenas())}</cenas>"
    return {
        **stub_registry(),
        "fatos": FatosAgent(
            FakeProvider([invented, fatos] if show_correction else [fatos], MODEL), FatosRules(min_facts=3)
        ),
        "roteiro": RoteiroAgent(FakeProvider([roteiro], MODEL), evals.ROTEIRO_RULES),
        "cenas": CenasAgent(FakeProvider([cenas], MODEL)),
        "montagem": MontagemAdapter(),
    }


def demo_registry() -> Registry:
    return scripted_registry(show_correction=True)


@dataclass(frozen=True)
class Limits:
    sessions: int = 40
    idle_seconds: float = 15 * 60  # sessão parada há mais tempo pode ser descartada
    new_per_minute: int = 30
    actions: int = 150  # POSTs por sessão
    body_bytes: int = 16_384


@dataclass
class Session:
    app: FastAPI
    folder: Path
    seen: float
    actions: int = 0


@dataclass
class DemoServer:
    """Aplicação ASGI: manda cada visitante (cookie) para a sua própria instância da API, com pasta própria."""

    root: Path
    limits: Limits = field(default_factory=Limits)
    clock: Any = time.monotonic
    background: bool = True

    def __post_init__(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._base = self._app(self.root / "vazio")
        self._sessions: dict[str, Session] = {}
        self._created: deque[float] = deque()
        self._lock = threading.Lock()

    def _app(self, folder: Path) -> FastAPI:
        return create_app(folder, demo_registry, background=self.background, demo=True)

    def _drop(self, sid: str) -> None:
        session = self._sessions.pop(sid, None)
        if session:
            shutil.rmtree(session.folder, ignore_errors=True)

    def _create(self) -> str | None:
        """Nova sessão, ou None se o teto foi atingido. Nunca derruba quem está usando para dar lugar a outro."""
        with self._lock:
            now = self.clock()
            while self._created and now - self._created[0] > 60:
                self._created.popleft()
            for sid in [s for s, v in self._sessions.items() if now - v.seen > self.limits.idle_seconds]:
                self._drop(sid)
            if (
                len(self._sessions) >= self.limits.sessions
                or len(self._created) >= self.limits.new_per_minute
            ):
                return None
            self._created.append(now)
            sid = secrets.token_urlsafe(16)
            folder = self.root / secrets.token_hex(8)  # a pasta não revela o cookie
            run_dir = Runner.init(folder, SLUG, TEMA, ["01"])
            prepare_video(run_dir / "video")
            self._sessions[sid] = Session(self._app(folder), folder, now)
            return sid

    @staticmethod
    def _cookie(headers: Headers) -> str:
        try:
            morsel = SimpleCookie(headers.get("cookie", "")).get(COOKIE)
        except CookieError:
            return ""
        return morsel.value if morsel else ""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/runs"):
            await self._base(scope, receive, send)
            return
        headers = Headers(scope=scope)
        method, sid = scope["method"], self._cookie(headers)
        refusal = self._refuse_body(method, headers)
        if refusal:
            await refusal(scope, receive, send)
            return
        session = self._sessions.get(sid)
        if session is None:
            if method != "GET" or scope["path"] != "/api/runs":
                await _error(410, "sessão expirada: recarregue a página")(scope, receive, send)
                return
            sid = await run_in_threadpool(self._create) or ""
            session = self._sessions.get(sid)
            if session is None:
                await _error(503, "demonstração cheia: tente de novo em alguns minutos")(scope, receive, send)
                return
            send = _with_cookie(send, sid, headers.get("x-forwarded-proto") == "https")
        session.seen = self.clock()
        if method != "GET":
            session.actions += 1
            if session.actions > self.limits.actions:
                await _error(429, "limite de ações desta sessão")(scope, receive, send)
                return
        await session.app(scope, receive, send)

    def _refuse_body(self, method: str, headers: Headers) -> Response | None:
        if method == "GET":
            return None
        size = headers.get("content-length", "")
        if not (size.isascii() and size.isdigit()):
            return _error(411, "informe Content-Length")
        return _error(413, "requisição grande demais") if int(size) > self.limits.body_bytes else None


def _error(status: int, detail: str) -> Response:
    return JSONResponse({"detail": detail}, status_code=status)


def _with_cookie(send, sid: str, secure: bool):
    value = f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Lax" + ("; Secure" if secure else "")

    async def wrapped(message) -> None:
        if message["type"] == "http.response.start":
            MutableHeaders(scope=message).append("set-cookie", value)
        await send(message)

    return wrapped
