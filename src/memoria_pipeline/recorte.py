"""Recorte de figurinhas: fundo verde chapado -> PNG com transparência.

Não assume #00FF00: a cor do fundo é estimada pela borda da imagem (geradores devolvem verdes variados) e só vale se
a borda for de fato verde; senão o recorte é recusado em vez de apagar o desenho. O fundo é o que o verde alcança
**a partir das bordas** (preenchimento por inundação) mais os **furos**: regiões internas com a cor do fundo
(o buraco de uma chave). Um verde de outra tonalidade dentro do objeto, cercado por outras cores, é preservado. A borda ganha transparência gradual (suavização) e só os pixels de borda perdem o reflexo verde
(sem alterar as cores do interior). Só entra transparência: a imagem não é recortada nem redimensionada.
"""

from __future__ import annotations

import io
from collections import deque
from dataclasses import dataclass
from statistics import median

from PIL import Image

MAX_PIXELS = 4_000_000
MIN_KEY_GREENNESS = 60  # (g - max(r, b)) mínimo da borda para tratá-la como fundo verde
BORDER_GREEN_SHARE = 0.9  # fração da borda que precisa ser verde
LOW, HIGH = 0.30, 0.65  # fração da "verdura" do fundo: abaixo = opaco, acima = transparente
HOLE_TOLERANCE = 48  # distância RGB até a cor do fundo para um pixel interno contar como furo
MIN_TRANSPARENT, MAX_TRANSPARENT = 0.10, 0.97


class CutoutError(ValueError):
    pass


@dataclass
class Cutout:
    png: bytes
    key: tuple[int, int, int]
    transparent: float  # fração dos pixels totalmente transparentes
    size: tuple[int, int]


def _greenness(px: tuple[int, int, int]) -> int:
    r, g, b = px
    return g - max(r, b)


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    return sum((p - q) ** 2 for p, q in zip(a, b, strict=True)) ** 0.5


def _border_pixels(w: int, h: int) -> list[tuple[int, int]]:
    top = [(x, 0) for x in range(w)]
    bottom = [(x, h - 1) for x in range(w)]
    sides = [(0, y) for y in range(1, h - 1)] + [(w - 1, y) for y in range(1, h - 1)]
    return top + bottom + sides


def _estimate_key(pixels, w: int, h: int) -> tuple[tuple[int, int, int], float]:
    ring = [pixels[x, y] for x, y in _border_pixels(w, h)]
    green = [p for p in ring if _greenness(p) >= MIN_KEY_GREENNESS]
    share = len(green) / len(ring)
    if share < BORDER_GREEN_SHARE:
        raise CutoutError(f"o fundo não é verde chapado (só {share:.0%} da borda é verde)")
    key = tuple(int(median(c)) for c in zip(*green, strict=True))
    return key, share  # type: ignore[return-value]


def _background_mask(pixels, w: int, h: int, threshold: float, key: tuple[int, int, int]) -> bytearray:
    """1 onde o pixel é 'verde de fundo' E alcançável, por pixels assim, da borda ou de um furo (cor do fundo)."""
    like = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            if _greenness(pixels[x, y]) >= threshold:
                like[row + x] = 1
    reach = bytearray(w * h)
    queue: deque[int] = deque()
    seeds = _border_pixels(w, h) + [
        (x, y)
        for y in range(h)
        for x in range(w)
        if like[y * w + x] and _distance(pixels[x, y], key) <= HOLE_TOLERANCE
    ]
    for x, y in seeds:
        i = y * w + x
        if like[i] and not reach[i]:
            reach[i] = 1
            queue.append(i)
    while queue:
        i = queue.popleft()
        x, y = i % w, i // w
        for nx, ny in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if 0 <= nx < w and 0 <= ny < h:
                j = ny * w + nx
                if like[j] and not reach[j]:
                    reach[j] = 1
                    queue.append(j)
    return reach


def cutout(data: bytes) -> Cutout:
    try:
        src = Image.open(io.BytesIO(data))
        src.load()
    except Exception as exc:
        raise CutoutError(f"imagem ilegível: {exc}") from exc
    w, h = src.size
    if w * h > MAX_PIXELS:
        raise CutoutError(f"imagem grande demais para recortar ({w}x{h})")
    rgb = src.convert("RGB")
    pixels = rgb.load()
    key, _ = _estimate_key(pixels, w, h)
    kg = _greenness(key)
    solid_below, clear_above = kg * LOW, kg * HIGH
    reach = _background_mask(pixels, w, h, solid_below, key)

    out = Image.new("RGBA", (w, h))
    dst = out.load()
    clear = 0
    for y in range(h):
        for x in range(w):
            r, g, b = pixels[x, y]
            if not reach[y * w + x]:
                dst[x, y] = (r, g, b, 255)
                continue
            gr = g - max(r, b)
            if gr >= clear_above:
                dst[x, y] = (r, min(g, max(r, b)), b, 0)
                clear += 1
                continue
            alpha = round(255 * (clear_above - gr) / (clear_above - solid_below))
            dst[x, y] = (r, min(g, max(r, b)), b, max(0, min(255, alpha)))  # borda: tira o reflexo verde
    fraction = clear / (w * h)
    if not MIN_TRANSPARENT <= fraction <= MAX_TRANSPARENT:
        raise CutoutError(f"recorte suspeito: {fraction:.0%} da imagem ficou transparente")
    buf = io.BytesIO()
    out.save(buf, "PNG")
    return Cutout(buf.getvalue(), key, fraction, (w, h))
