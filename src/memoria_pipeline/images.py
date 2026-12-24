"""Geração de imagens por API atrás de uma interface (`ImageProvider`), usada pelo estágio `imagens`.

- O modelo de imagem é obrigatório (`GEMINI_IMAGE_MODEL`): ids mudam, então não há padrão chutado.
- A chave (`GEMINI_API_KEY`) vai só no cabeçalho. Chamada real só quando o operador liga `--images gemini`.
- Cada imagem custa dinheiro: o adaptador tem teto de imagens por execução e nunca regenera o que já existe.
- Custo: tokens de saída reportados pela API; em dólar só se `GEMINI_IMAGE_USD_PER_MTOK_OUT` estiver definido
  (preço muda, então não vai fixo no código).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import struct
import time
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from .llm import GEMINI_URL, LLMError, Transport, _http_transport
from .state import Cost

ASPECTS = ("1:1", "16:9", "9:16", "4:3", "3:4", "3:2", "2:3")
EXTENSIONS = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}


class ImageError(RuntimeError):
    pass


class ImageBlocked(ImageError):
    """A API respondeu mas não devolveu imagem (filtro de segurança, recusa)."""


@dataclass(frozen=True)
class ImageRequest:
    prompt: str
    aspect: str = "16:9"


@dataclass
class ImageResult:
    data: bytes
    mime: str
    cost: Cost = field(default_factory=Cost)

    @property
    def extension(self) -> str:
        return EXTENSIONS.get(self.mime, ".bin")


class ImageProvider(Protocol):
    name: str
    model: str

    def generate(self, request: ImageRequest) -> ImageResult: ...


def png_pixels(width: int, height: int, pixel: Callable[[int, int], tuple[int, int, int]]) -> bytes:
    """PNG RGB de 8 bits a partir de uma função de pixel, só com a biblioteca padrão."""

    def chunk(kind: bytes, payload: bytes) -> bytes:
        body = kind + payload
        return struct.pack(">I", len(payload)) + body + struct.pack(">I", zlib.crc32(body))

    raw = b"".join(b"\x00" + b"".join(bytes(pixel(x, y)) for x in range(width)) for y in range(height))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """PNG de cor sólida."""
    return png_pixels(width, height, lambda x, y: rgb)


class FakeImageProvider:
    """Imagem de cor sólida derivada do prompt: demonstração e testes, sem rede e sem custo."""

    name, model = "fake", "fake-solid"

    def __init__(self) -> None:
        self.calls: list[ImageRequest] = []

    def generate(self, request: ImageRequest) -> ImageResult:
        self.calls.append(request)
        h = hashlib.sha256(request.prompt.encode()).digest()
        w, ht = (64, 36) if request.aspect == "16:9" else (36, 64) if request.aspect == "9:16" else (48, 48)
        color = (h[0], h[1], h[2])
        if "fundo verde" in request.prompt.lower():  # figurinha: objeto no centro sobre verde chapado
            obj = (max(color[0], 120), min(color[1], 90), color[2])
            inside = lambda x, y: abs(x - w / 2) < w / 4 and abs(y - ht / 2) < ht / 4
            return ImageResult(
                png_pixels(w, ht, lambda x, y: obj if inside(x, y) else (20, 210, 20)), "image/png"
            )
        return ImageResult(png(w, ht, color), "image/png")


class GeminiImageProvider:
    name = "gemini"

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        transport: Transport | None = None,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        usd_per_mtok_out: float | None = None,
        timeout: float = 180.0,
    ):
        self.model = model or os.environ.get("GEMINI_IMAGE_MODEL", "")
        if not self.model:
            raise ImageError(
                "defina o modelo de imagem em GEMINI_IMAGE_MODEL (id de um modelo que gera imagens)"
            )
        env_price = os.environ.get("GEMINI_IMAGE_USD_PER_MTOK_OUT")
        self.price = (
            usd_per_mtok_out if usd_per_mtok_out is not None else float(env_price) if env_price else 0.0
        )
        self._key, self._transport, self._retries = api_key, transport or _http_transport, retries
        self._sleep, self._timeout = sleep, timeout

    def generate(self, request: ImageRequest) -> ImageResult:
        key = self._key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise ImageError("GEMINI_API_KEY não definida")
        if request.aspect not in ASPECTS:
            raise ImageError(f"proporção não suportada: {request.aspect}")
        body = {
            "contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
            "generationConfig": {
                "responseModalities": ["IMAGE"],
                "imageConfig": {"aspectRatio": request.aspect},
            },
        }
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        started = time.monotonic()
        data = self._post(GEMINI_URL.format(model=self.model), headers, body)
        return self._parse(data, time.monotonic() - started)

    def _post(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        for attempt in range(self._retries):
            try:
                return self._transport(url, headers, body, self._timeout)
            except LLMError as exc:
                transient = any(f"HTTP {c}" in str(exc) for c in (429, 500, 502, 503, 504))
                if not transient or attempt == self._retries - 1:
                    raise ImageError(str(exc)) from exc
                self._sleep(2.0 * 2**attempt)
        raise ImageError("sem resposta")  # inalcançável com retries >= 1

    def _parse(self, data: dict[str, Any], seconds: float) -> ImageResult:
        block = (data.get("promptFeedback") or {}).get("blockReason")
        if block:
            raise ImageBlocked(f"prompt bloqueado: {block}")
        parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        for part in parts:
            inline = part.get("inlineData") or part.get("inline_data")
            if not inline:
                continue
            try:
                raw = base64.b64decode(inline["data"], validate=True)
            except (binascii.Error, KeyError) as exc:
                raise ImageError("imagem em formato inválido na resposta") from exc
            usage = data.get("usageMetadata") or {}
            out_tokens = int(usage.get("candidatesTokenCount") or 0)
            cost = Cost(
                input_tokens=int(usage.get("promptTokenCount") or 0),
                output_tokens=out_tokens,
                usd=out_tokens * self.price / 1_000_000,
                seconds=seconds,
            )
            return ImageResult(raw, inline.get("mimeType") or inline.get("mime_type") or "image/png", cost)
        reason = (data.get("candidates") or [{}])[0].get("finishReason", "sem imagem")
        raise ImageBlocked(f"a API não devolveu imagem ({reason})")


def provider_from_name(name: str) -> ImageProvider:
    if name == "fake":
        return FakeImageProvider()
    if name == "gemini":
        return GeminiImageProvider()
    raise ImageError(f"provedor de imagem desconhecido: {name!r} (use fake ou gemini)")
