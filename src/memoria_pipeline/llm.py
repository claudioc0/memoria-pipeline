"""Interface de provedor de LLM: o resto do pipeline só conhece `LLMProvider`.

`AnthropicProvider` fala com a API real (SDK oficial); `FakeProvider` devolve respostas roteirizadas e
permite testar os agentes sem rede, sem chave e sem custo.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .state import Cost

# USD por milhão de tokens (entrada, saída). Tabela de referência para o relatório de custo.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
DEFAULT_MODEL = "claude-opus-5-5"


@dataclass(frozen=True)
class LLMRequest:
    system: str
    user: str
    max_tokens: int = 32000
    effort: str = "high"
    images: tuple[Path, ...] = ()  # PNG/JPEG anexados à mensagem do usuário (crítico visual)


@dataclass(frozen=True)
class LLMResponse:
    text: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    request_id: str | None = None

    def cost(self) -> Cost:
        price_in, price_out = PRICES.get(self.model, (0.0, 0.0))
        usd = (self.input_tokens * price_in + self.output_tokens * price_out) / 1_000_000
        return Cost(
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            usd=round(usd, 6),
            seconds=round(self.seconds, 3),
        )


class LLMError(RuntimeError):
    """Falha do provedor que o agente não deve mascarar (recusa, corte por tamanho, chave ausente)."""


class LLMProvider(Protocol):
    model: str

    def complete(self, request: LLMRequest) -> LLMResponse: ...


def _media_type(path: Path) -> str:
    return "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"


def _anthropic_content(request: LLMRequest):
    if not request.images:
        return request.user
    blocks: list[dict] = []
    for img in request.images:
        data = base64.standard_b64encode(img.read_bytes()).decode()
        blocks.append(
            {"type": "image", "source": {"type": "base64", "media_type": _media_type(img), "data": data}}
        )
    blocks.append({"type": "text", "text": request.user})
    return blocks


class AnthropicProvider:
    """Provedor real. Lê a credencial do ambiente (ANTHROPIC_API_KEY ou `ant auth login`); nunca recebe chave no código."""

    def __init__(self, model: str | None = None, client: object | None = None):
        self.model = model or os.environ.get("MEMORIA_MODEL", DEFAULT_MODEL)
        self._client = client

    def _get_client(self):
        if self._client is None:
            import anthropic  # importação tardia: o pacote só é exigido quando há chamada real

            self._client = anthropic.Anthropic()
        return self._client

    def complete(self, request: LLMRequest) -> LLMResponse:
        client = self._get_client()
        started = time.monotonic()
        # Streaming: saídas longas (roteiro inteiro) estouram o timeout de uma requisição comum.
        with client.messages.stream(  # type: ignore[attr-defined]
            model=self.model,
            max_tokens=request.max_tokens,
            system=request.system,
            thinking={"type": "adaptive"},
            output_config={"effort": request.effort},
            messages=[{"role": "user", "content": _anthropic_content(request)}],
        ) as stream:
            message = stream.get_final_message()
        if message.stop_reason == "refusal":
            raise LLMError(f"o modelo recusou a requisição ({getattr(message, 'stop_details', None)})")
        if message.stop_reason == "max_tokens":
            raise LLMError("resposta cortada por max_tokens; aumente o limite")
        text = "".join(b.text for b in message.content if b.type == "text")
        return LLMResponse(
            text=text,
            model=message.model if isinstance(message.model, str) else self.model,
            input_tokens=message.usage.input_tokens,
            output_tokens=message.usage.output_tokens,
            seconds=time.monotonic() - started,
            request_id=getattr(message, "_request_id", None),
        )


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
_BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}

Transport = Callable[[str, dict[str, str], dict, float], dict]


def _http_transport(url: str, headers: dict[str, str], body: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise LLMError(f"HTTP {exc.code} do Gemini: {detail}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"falha de rede ao chamar o Gemini: {exc.reason}") from exc


class GeminiProvider:
    """Provedor Gemini por REST (stdlib, sem SDK). A chave vem de GEMINI_API_KEY e vai só no cabeçalho.

    O modelo é obrigatório (argumento ou MEMORIA_MODEL): ids de modelo mudam, então não há padrão chutado.
    Sem tabela de preço, `usd` fica em 0 e só os tokens são contabilizados.
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        transport: Transport | None = None,
        timeout: float = 600.0,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.model = model or os.environ.get("MEMORIA_MODEL", "")
        if not self.model:
            raise LLMError(
                "defina o modelo do Gemini em MEMORIA_MODEL (ex.: o id de um modelo de texto da sua conta)"
            )
        self._key, self._transport, self._timeout = api_key, transport or _http_transport, timeout
        self._retries, self._sleep = retries, sleep

    def complete(self, request: LLMRequest) -> LLMResponse:
        key = self._key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise LLMError("GEMINI_API_KEY não definida")
        body = {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": [{"role": "user", "parts": _gemini_parts(request)}],
            "generationConfig": {"maxOutputTokens": request.max_tokens},
        }
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        url = GEMINI_URL.format(model=self.model)
        started = time.monotonic()
        for attempt in range(self._retries):
            try:
                data = self._transport(url, headers, body, self._timeout)
                break
            except LLMError as exc:
                transient = any(f"HTTP {c}" in str(exc) for c in (429, 500, 502, 503, 504))
                if not transient or attempt == self._retries - 1:
                    raise
                self._sleep(2.0 * 2**attempt)
        block = (data.get("promptFeedback") or {}).get("blockReason")
        if block:
            raise LLMError(f"pedido bloqueado pelo Gemini ({block})")
        candidates = data.get("candidates") or []
        if not candidates:
            raise LLMError("resposta do Gemini sem candidatos")
        cand = candidates[0]
        reason = cand.get("finishReason", "STOP")
        if reason == "MAX_TOKENS":
            raise LLMError("resposta cortada por max_tokens; aumente o limite")
        if reason in _BLOCKED:
            raise LLMError(f"resposta bloqueada pelo Gemini ({reason})")
        text = "".join(part.get("text", "") for part in (cand.get("content") or {}).get("parts", []))
        usage = data.get("usageMetadata") or {}
        return LLMResponse(
            text=text,
            model=self.model,
            input_tokens=usage.get("promptTokenCount", 0),
            output_tokens=usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
            seconds=time.monotonic() - started,
        )


def _gemini_parts(request: LLMRequest) -> list[dict]:
    parts: list[dict] = [
        {
            "inlineData": {
                "mimeType": _media_type(i),
                "data": base64.standard_b64encode(i.read_bytes()).decode(),
            }
        }
        for i in request.images
    ]
    parts.append({"text": request.user})
    return parts


def provider_from_env(name: str | None = None) -> LLMProvider:
    """`gemini` (padrão) ou `anthropic`, escolhido por argumento ou MEMORIA_PROVIDER."""
    name = (name or os.environ.get("MEMORIA_PROVIDER", "gemini")).lower()
    if name == "gemini":
        return GeminiProvider()
    if name == "anthropic":
        return AnthropicProvider()
    raise LLMError(f"provedor desconhecido: {name} (use gemini ou anthropic)")


class FakeProvider:
    """Respostas roteirizadas, em ordem; o último item se repete. Guarda as requisições para asserção."""

    def __init__(self, replies: Sequence[str | Callable[[LLMRequest], str]], model: str = DEFAULT_MODEL):
        if not replies:
            raise ValueError("FakeProvider precisa de ao menos uma resposta")
        self.model = model
        self._replies = list(replies)
        self.requests: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        reply = self._replies[min(len(self.requests) - 1, len(self._replies) - 1)]
        text = reply(request) if callable(reply) else reply
        # Tokens estimados (4 caracteres por token) só para exercitar a contabilidade de custo.
        return LLMResponse(
            text=text,
            model=self.model,
            input_tokens=(len(request.system) + len(request.user)) // 4,
            output_tokens=len(text) // 4,
        )
