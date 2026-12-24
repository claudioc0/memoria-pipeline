import io
import random

import pytest
from PIL import Image, ImageDraw

from memoria_pipeline.recorte import CutoutError, cutout

GREEN = (20, 210, 20)


def render(size=120, bg=GREEN, noise=0, ring_green_inside=False, hole=False, fmt="PNG", seed=1):
    """Objeto vermelho (disco) com borda suavizada sobre fundo, opcionalmente ruidoso e com verde interno."""
    big = Image.new("RGB", (size * 4, size * 4), bg)
    d = ImageDraw.Draw(big)
    d.ellipse([size * 1.0, size * 1.0, size * 3.0, size * 3.0], fill=(200, 30, 30))
    if ring_green_inside:  # parte verde (outra tonalidade) do objeto, cercada de vermelho
        d.rectangle([size * 1.8, size * 1.8, size * 2.2, size * 2.2], fill=(90, 160, 60))
    if hole:  # furo com a cor exata do fundo, cercado pelo objeto
        d.rectangle([size * 1.8, size * 1.8, size * 2.2, size * 2.2], fill=bg)
    img = big.resize((size, size), Image.LANCZOS)  # reduz com suavização: borda com mistura
    if noise:
        rnd = random.Random(seed)
        px = img.load()
        for y in range(size):
            for x in range(size):
                r, g, b = px[x, y]
                px[x, y] = tuple(max(0, min(255, c + rnd.randint(-noise, noise))) for c in (r, g, b))
    buf = io.BytesIO()
    img.save(buf, fmt, quality=90) if fmt == "JPEG" else img.save(buf, fmt)
    return buf.getvalue()


def alpha_of(result):
    return Image.open(io.BytesIO(result.png)).convert("RGBA").split()[3]


def test_background_becomes_transparent_and_object_stays_opaque():
    res = cutout(render())
    a = alpha_of(res)
    w = res.size[0]
    assert a.getpixel((2, 2)) == 0 and a.getpixel((w - 3, w - 3)) == 0  # cantos
    assert a.getpixel((w // 2, w // 2)) == 255  # centro do objeto
    assert 0.3 < res.transparent < 0.85 and res.size == (120, 120)  # sem recortar nem redimensionar
    assert all(abs(c - k) < 15 for c, k in zip(res.key, GREEN, strict=True))


def test_edge_is_smooth_and_has_no_green_fringe():
    res = cutout(render())
    img = Image.open(io.BytesIO(res.png)).convert("RGBA")
    partial = [(x, y) for y in range(120) for x in range(120) if 0 < img.getpixel((x, y))[3] < 255]
    assert len(partial) > 20  # há suavização
    for x, y in partial:
        r, g, b, _ = img.getpixel((x, y))
        assert g <= max(r, b)  # sem reflexo verde na borda


def test_interior_green_of_another_shade_is_part_of_the_object():
    res = cutout(render(ring_green_inside=True))
    a = alpha_of(res)
    c = res.size[0] // 2
    assert a.getpixel((c, c)) == 255  # o verde-oliva no meio do objeto continua opaco


def test_a_hole_with_the_background_color_becomes_transparent_too():
    res = cutout(render(hole=True, noise=6))
    c = res.size[0] // 2
    assert alpha_of(res).getpixel((c, c)) == 0  # o buraco de uma chave é fundo, não objeto


def test_noisy_background_and_jpeg_artifacts_still_cut_cleanly():
    for fmt in ("PNG", "JPEG"):
        res = cutout(render(noise=12, fmt=fmt))
        a = alpha_of(res)
        assert a.getpixel((3, 3)) == 0 and a.getpixel((60, 60)) == 255, fmt


def test_a_different_green_is_estimated_from_the_border():
    res = cutout(render(bg=(60, 170, 90)))  # verde "folha", não #00FF00
    assert alpha_of(res).getpixel((2, 2)) == 0
    assert abs(res.key[1] - 170) < 15


@pytest.mark.parametrize(
    ("bg", "expected"),
    [((200, 180, 140), "não é verde"), ((30, 30, 200), "não é verde")],
)
def test_refuses_when_the_background_is_not_green(bg, expected):
    with pytest.raises(CutoutError, match=expected):
        cutout(render(bg=bg))


def test_refuses_suspicious_results_and_unreadable_data():
    all_green = Image.new("RGB", (40, 40), GREEN)
    buf = io.BytesIO()
    all_green.save(buf, "PNG")
    with pytest.raises(CutoutError, match="suspeito"):
        cutout(buf.getvalue())
    with pytest.raises(CutoutError, match="ilegível"):
        cutout(b"isto nao e imagem")


def test_oversized_images_are_refused_before_processing():
    big = Image.new("RGB", (2100, 2100), GREEN)
    buf = io.BytesIO()
    big.save(buf, "PNG")
    with pytest.raises(CutoutError, match="grande demais"):
        cutout(buf.getvalue())
