"""API HTTP do pipeline: as mesmas operações do CLI (criar, rodar, aprovar, rejeitar) para a interface web e para
automações (n8n, scripts). O estado vem de `state.yaml`; quem muda o estado continua sendo o `Runner`.

- `run`, `approve` e `reject` podem demorar minutos (agentes de LLM), então rodam em segundo plano: a chamada
  responde 202 e o cliente consulta `GET /api/runs/{slug}` até `job.state` deixar de ser `running`.
- Uma execução tem no máximo um trabalho por vez (409 se já houver um).
- `MEMORIA_API_TOKEN` liga a autenticação por `Authorization: Bearer`. Sem token, o servidor só aceita escutar em
  endereço local (ver `serve` no CLI).
"""

from __future__ import annotations

import hmac
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .adapters import Registry
from .events import EventLog
from .metrics import video_metrics
from .runner import Outcome, Runner, run_dir_for
from .stages import BY_ID
from .state import Status, VideoState
from .webhook import Notifier

log = logging.getLogger(__name__)
STATE_FILE = "state.yaml"
MAX_CHAPTERS = 30
CHAPTER_IDS = [f"{i:02d}" for i in range(1, MAX_CHAPTERS + 1)]
WEB_DIR = Path(__file__).parent / "web"
TEXT_SUFFIXES = {".md", ".txt", ".json", ".yaml", ".yml", ".html", ".css", ".js"}
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}
MAX_TEXT_BYTES = 200_000


class NewRun(BaseModel):
    slug: str
    tema: str = Field(min_length=1, max_length=300)
    chapters: int = Field(default=7, ge=1, le=MAX_CHAPTERS)


class Decision(BaseModel):
    note: str = Field(default="", max_length=2000)


def outcome_dict(out: Outcome) -> dict[str, Any]:
    return {"kind": out.kind, "gate": out.gate, "failed": out.failed}


class Jobs:
    """Um trabalho por execução. `background=False` roda na hora (testes determinísticos)."""

    def __init__(
        self, background: bool = True, on_finish: Callable[[str, dict[str, Any]], None] | None = None
    ):
        self.background = background
        self.on_finish = on_finish
        self._lock = threading.Lock()
        self._jobs: dict[str, dict[str, Any]] = {}

    def get(self, slug: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(slug)
            return dict(job) if job else None

    def start(self, slug: str, action: str, fn: Callable[[], Outcome]) -> dict[str, Any]:
        with self._lock:
            current = self._jobs.get(slug)
            if current and current["state"] == "running":
                raise HTTPException(409, f"já há um trabalho em andamento ({current['action']})")
            self._jobs[slug] = {"action": action, "state": "running"}

        def work() -> None:
            try:
                result: dict[str, Any] = {"state": "done", "outcome": outcome_dict(fn())}
            # a falha vai para o cliente; não derruba o servidor
            except Exception as exc:  # noqa: BLE001
                result = {"state": "error", "error": f"{type(exc).__name__}: {exc}"}
            with self._lock:
                self._jobs[slug] = {"action": action, **result}
            if self.on_finish:
                try:
                    self.on_finish(slug, {"action": action, **result})
                except Exception:
                    log.exception("falha ao avisar o fim do trabalho de %s", slug)

        if self.background:
            threading.Thread(target=work, name=f"job-{slug}", daemon=True).start()
        else:
            work()
        return self.get(slug) or {}


def pending_gate(st: VideoState, registry: Registry) -> dict[str, Any] | None:
    """Portão aberto, lido do estado (barato; não abre o grafo). Equivale ao `interrupt` pendente do LangGraph."""
    for stage in st.order:
        rec = st.stages[stage]
        pairs = [(None, rec)] if not rec.items else sorted(rec.items.items())
        for item, r in pairs:
            if r.status == Status.AWAITING_APPROVAL:
                spec = BY_ID[stage]
                return {
                    "stage": stage,
                    "item": item,
                    "title": spec.title,
                    "gate": "manual" if registry.get(stage) is None else "approval",
                    "writes": list(spec.writes),
                    "note": spec.note,
                    "note_atual": r.note,
                    "artifacts": [a.path for a in r.artifacts],
                }
    return None


def run_view(st: VideoState, registry: Registry) -> dict[str, Any]:
    stages = []
    for stage in st.order:
        rec = st.stages[stage]
        spec = BY_ID[stage]
        stages.append(
            {
                "id": stage,
                "title": spec.title,
                "kind": spec.kind.value,
                "status": rec.effective_status.value,
                "attempts": rec.attempts + sum(i.attempts for i in rec.items.values()),
                "note": rec.note,
                "items": {ch: r.effective_status.value for ch, r in sorted(rec.items.items())},
                "usd": round(rec.cost.usd + sum(i.cost.usd for i in rec.items.values()), 4),
            }
        )
    c = st.total_cost()
    return {
        "slug": st.slug,
        "tema": st.tema,
        "chapters": st.chapters,
        "stages": stages,
        "gate": pending_gate(st, registry),
        "cost": {
            "input_tokens": c.input_tokens,
            "output_tokens": c.output_tokens,
            "usd": round(c.usd, 4),
            "seconds": round(c.seconds, 1),
        },
    }


def create_app(
    runs_dir: Path | str,
    registry_factory: Callable[[], Registry],
    token: str | None = None,
    background: bool = True,
    notifier: Notifier | None = None,
    public_url: str | None = None,
    demo: bool = False,
) -> FastAPI:
    runs = Path(runs_dir)

    def finished(slug: str, job: dict[str, Any]) -> None:
        """Avisa o receptor (n8n etc.) do que aconteceu; falha de entrega vai para o log de eventos."""
        if notifier is None:
            return
        run_dir = run_dir_for(runs, slug)
        st = VideoState.load(run_dir / STATE_FILE)
        out = job.get("outcome") or {}
        kind = {"gate": "gate_opened", "finished": "run_finished", "failed": "run_failed"}.get(
            out.get("kind"), "job_error"
        )
        gate = pending_gate(st, registry_factory())
        payload = {
            "event": kind,
            "slug": slug,
            "tema": st.tema,
            "action": job["action"],
            "gate": gate,
            "failed": out.get("failed"),
            "error": job.get("error"),
            "cost_usd": round(st.total_cost().usd, 4),
            "url": f"{public_url.rstrip('/')}/#{slug}" if public_url else None,
        }
        try:
            notifier(payload)
            EventLog(run_dir / "events.jsonl").emit("webhook_sent", webhook_event=kind)
        # receptor fora do ar não pode derrubar o servidor
        except Exception as exc:  # noqa: BLE001
            EventLog(run_dir / "events.jsonl").emit("webhook_failed", webhook_event=kind, error=str(exc))

    jobs = Jobs(background, finished)
    app = FastAPI(
        title="memoria-pipeline", version="0.1.0", docs_url="/api/docs", openapi_url="/api/openapi.json"
    )

    def auth(request: Request) -> None:
        if not token:
            return
        given = request.headers.get("authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
            raise HTTPException(401, "token ausente ou inválido")

    def locate_run(slug: str) -> Path:
        try:
            run_dir = run_dir_for(runs, slug)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not (run_dir / STATE_FILE).exists():
            raise HTTPException(404, f"execução não encontrada: {slug}")
        return run_dir

    def load(slug: str) -> tuple[Path, VideoState]:
        run_dir = locate_run(slug)
        return run_dir, VideoState.load(run_dir / STATE_FILE)

    @app.exception_handler(ValueError)
    async def _bad_value(_: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/info")
    def info() -> dict[str, bool]:
        """A página usa isto para saber se é a demonstração pública (sem token e sem criar execuções)."""
        return {"demo": demo}

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", media_type="text/html")

    api = [Depends(auth)]

    @app.get("/api/runs", dependencies=api)
    def list_runs() -> list[dict[str, Any]]:
        rows = []
        for path in sorted(runs.glob(f"*/{STATE_FILE}")):
            st = VideoState.load(path)
            gate = pending_gate(st, registry_factory())
            job = jobs.get(st.slug)
            rows.append(
                {
                    "slug": st.slug,
                    "tema": st.tema,
                    "gate": gate["title"] if gate else None,
                    "running": bool(job and job["state"] == "running"),
                    "usd": round(st.total_cost().usd, 4),
                }
            )
        return rows

    @app.post("/api/runs", status_code=201, dependencies=api)
    def create_run(body: NewRun) -> dict[str, Any]:
        if demo:
            raise HTTPException(403, "a demonstração não cria execuções: use a que já está na lista")
        try:
            run_dir = Runner.init(runs, body.slug, body.tema, CHAPTER_IDS[: body.chapters])
        except FileExistsError as exc:
            raise HTTPException(409, str(exc)) from exc
        return run_view(VideoState.load(run_dir / STATE_FILE), registry_factory())

    @app.get("/api/runs/{slug}", dependencies=api)
    def get_run(slug: str) -> dict[str, Any]:
        _, st = load(slug)
        return {**run_view(st, registry_factory()), "job": jobs.get(slug)}

    def runner_for(slug: str) -> Runner:
        return Runner(locate_run(slug), registry_factory())

    def launch(slug: str, action: str, step: Callable[[Runner], Outcome]) -> dict[str, Any]:
        locate_run(slug)

        def fn() -> Outcome:
            r = runner_for(slug)
            try:
                return step(r)
            finally:
                r.close()

        return jobs.start(slug, action, fn)

    @app.post("/api/runs/{slug}/run", status_code=202, dependencies=api)
    def run(slug: str) -> dict[str, Any]:
        return launch(slug, "run", lambda r: r.run())

    def decide(slug: str, approve: bool, body: Decision) -> dict[str, Any]:
        _, st = load(slug)
        if pending_gate(st, registry_factory()) is None:
            raise HTTPException(409, "não há portão pendente")
        return launch(slug, "approve" if approve else "reject", lambda r: r.decide(approve, body.note))

    @app.post("/api/runs/{slug}/approve", status_code=202, dependencies=api)
    def approve(slug: str, body: Decision | None = None) -> dict[str, Any]:
        return decide(slug, True, body or Decision())

    @app.post("/api/runs/{slug}/reject", status_code=202, dependencies=api)
    def reject(slug: str, body: Decision) -> dict[str, Any]:
        if not body.note.strip():
            raise HTTPException(422, "ao rejeitar, diga o que ajustar (note)")
        return decide(slug, False, body)

    @app.get("/api/runs/{slug}/events", dependencies=api)
    def events(slug: str, limit: Annotated[int, Query(ge=1, le=2000)] = 200) -> list[dict[str, Any]]:
        run_dir = locate_run(slug)
        return EventLog(run_dir / "events.jsonl").read()[-limit:]

    @app.get("/api/runs/{slug}/files", dependencies=api)
    def read_file(slug: str, path: Annotated[str, Query(min_length=1, max_length=300)]) -> Any:
        """Arquivo da pasta do vídeo (artefato de um portão). Só texto e imagens, sempre dentro de `video/`."""
        base = (locate_run(slug) / "video").resolve()
        target = (base / path).resolve()
        if not target.is_relative_to(base) or not target.is_file():
            raise HTTPException(404, "arquivo não encontrado")
        suffix = target.suffix.lower()
        if suffix in IMAGE_TYPES:
            return FileResponse(target, media_type=IMAGE_TYPES[suffix])
        if suffix not in TEXT_SUFFIXES:
            raise HTTPException(415, f"tipo não exibido: {suffix or 'sem extensão'}")
        data = target.read_bytes()
        return {
            "path": path,
            "truncated": len(data) > MAX_TEXT_BYTES,
            "text": data[:MAX_TEXT_BYTES].decode("utf-8", errors="replace"),
        }

    @app.get("/api/report", dependencies=api)
    def report() -> list[dict[str, Any]]:
        out = []
        for path in sorted(runs.glob(f"*/{STATE_FILE}")):
            m = video_metrics(path.parent)
            out.append(
                {
                    "slug": m.slug,
                    "usd": round(m.usd, 4),
                    "seconds": round(m.seconds, 1),
                    "gates": m.gates,
                    "first_pass_rate": m.first_pass_rate,
                    "rejections": m.rejections,
                    "failures": m.failures,
                    "agent_first_try_rate": m.agent_first_try_rate,
                }
            )
        return out

    return app


def token_from_env() -> str | None:
    return os.environ.get("MEMORIA_API_TOKEN") or None
