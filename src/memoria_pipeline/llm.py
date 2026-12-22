"""Interface de provedor de LLM: o resto do pipeline só conhece `LLMProvider`.

`AnthropicProvider` fala com a API real (SDK oficial); `FakeProvider` devolve respostas roteirizadas e
permite testar os agentes sem rede, sem chave e sem custo.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
            messages=[{"role": "user", "content": request.user}],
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
