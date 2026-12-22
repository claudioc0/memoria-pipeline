"""Posicionamento determinístico dos elementos de uma cena (1920×1080).

O mesmo cálculo serve ao validador ("texto dentro do quadro", sem sobreposição) e ao compilador:
o que o validador aprova é exatamente o que será desenhado.
"""

from __future__ import annotations

from dataclasses import dataclass

W, H = 1920, 1080
MARGIN_X, MARGIN_TOP, CAPTION_ZONE = 110, 140, 110
CHAR_W = 0.5  # largura média de um caractere em caixa alta, em múltiplos do tamanho da fonte
MIN_FONT = 54
VISUAL_SIZE = 420
VISUAL_X = 1360
VISUAL_Y0, VISUAL_STEP = 160, 470
TEXT_KINDS = ("text", "number", "stamp")


@dataclass(frozen=True)
class Placed:
    index: int  # posição do beat na cena
    kind: str
    x: int
    y: int
    w: int
    h: int
    font: int


def place(beats: list[tuple[str, str]]) -> list[Placed]:
    """`beats` = [(kind, text)] na ordem da cena. Texto empilha à esquerda, figuras ficam na coluna direita."""
    has_visual = any(k in ("sticker", "icon") for k, _ in beats)
    avail = (VISUAL_X - 80 if has_visual else W - MARGIN_X * 2) - MARGIN_X
    out: list[Placed] = []
    y, vis = MARGIN_TOP, 0
    for i, (kind, text) in enumerate(beats):
        n = max(1, len(text))
        if kind == "text":
            font = min(120, int(avail / (CHAR_W * n)))
            h = round(font * 1.1)
            out.append(Placed(i, kind, MARGIN_X, y, int(CHAR_W * font * n), h, font))
            y += h + 36
        elif kind == "number":
            font = min(240, int(avail / (CHAR_W * n)))
            h = round(font * 1.1)
            out.append(Placed(i, kind, MARGIN_X, y, int(CHAR_W * font * n), h, font))
            y += h + 36
        elif kind == "stamp":
            font = min(84, int((avail - 80) / (CHAR_W * n)))
            h = round(font * 1.1) + 40
            out.append(Placed(i, kind, MARGIN_X, y, int(CHAR_W * font * n) + 80, h, font))
            y += h + 36
        else:  # sticker, icon
            out.append(Placed(i, kind, VISUAL_X, VISUAL_Y0 + VISUAL_STEP * vis, VISUAL_SIZE, VISUAL_SIZE, 0))
            vis += 1
    return out


def frame_problems(placed: list[Placed]) -> list[str]:
    """Descreve o que sai do quadro, fica pequeno demais ou se sobrepõe."""
    problems: list[str] = []
    for p in placed:
        if p.kind in TEXT_KINDS and p.font < MIN_FONT:
            problems.append(
                f"elemento {p.index + 1} ({p.kind}) fica com fonte {p.font}px (<{MIN_FONT}): texto longo demais"
            )
        if p.x + p.w > W - MARGIN_X + 40 or p.y + p.h > H - CAPTION_ZONE:
            problems.append(f"elemento {p.index + 1} ({p.kind}) sai do quadro ou invade a zona da legenda")
    for i, a in enumerate(placed):
        for b in placed[i + 1 :]:
            if a.x < b.x + b.w and b.x < a.x + a.w and a.y < b.y + b.h and b.y < a.y + a.h:
                problems.append(f"elementos {a.index + 1} e {b.index + 1} se sobrepõem")
    return problems
