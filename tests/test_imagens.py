import base64
import json

import pytest

from memoria_pipeline.adapters import StageContext
from memoria_pipeline.agents.cenas import load_assets
from memoria_pipeline.cli import main
from memoria_pipeline.imagens import ImagensAdapter, parse_prompts
from memoria_pipeline.images import (
    FakeImageProvider,
    GeminiImageProvider,
    ImageBlocked,
    ImageError,
    ImageRequest,
    png,
    provider_from_name,
)
from memoria_pipeline.llm import LLMError
from memoria_pipeline.stages import BY_ID

PROMPTS = """\
## Capítulo 01
### ia-garagem · illustration · 16:9
Garagem de ônibus ao entardecer, ilustração editorial, sem texto.
### ia-estrada · illustration · 9:16
Estrada vazia ao amanhecer, sem logotipo.
### fig-chave · sticker · 1:1
Chave antiga sobre fundo verde.
"""


def make(tmp_path, prompts=PROMPTS):
    v = tmp_path / "video"
    (v / "imagens").mkdir(parents=True)
    (v / "imagens" / "prompts.md").write_text(prompts, encoding="utf-8")
    return v


def ctx(v, feedback=()):
    return StageContext(BY_ID["imagens"], None, "demo", v, list(feedback))


def test_parse_prompts_accepts_the_contract_and_negated_text():
    specs, problems = parse_prompts(PROMPTS)
    assert problems == [] and [s.id for s in specs] == ["ia-garagem", "ia-estrada", "fig-chave"]
    assert specs[1].aspect == "9:16" and specs[2].kind == "sticker"


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        ("### a · illustration · 16:9\nFachada com logotipo da empresa.", "pede texto"),
        ("### a · illustration · 16:9\nPlaca com texto escrito 'VIAÇÃO'.", "pede texto"),
        ("### a · illustration · 16:9\n", "prompt vazio"),
        ("### a · foto · 16:9\nAlgo.", "tipo 'foto' inválido"),
        ("### a · illustration · 5:7\nAlgo.", "proporção"),
        ("### a b · illustration · 16:9\nAlgo.", "título de bloco inválido"),
        ("### a · illustration · 16:9\nX.\n### a · illustration · 1:1\nY.", "id repetido"),
        ("### ../x · illustration · 16:9\nX.", "título de bloco inválido"),
    ],
)
def test_prompt_problems_are_reported(block, expected):
    _, problems = parse_prompts(block)
    assert any(expected in p for p in problems), problems


def test_generates_illustrations_writes_manifest_with_provenance(tmp_path):
    v = make(tmp_path)
    provider = FakeImageProvider()
    res = ImagensAdapter(provider)(ctx(v))
    assert len(provider.calls) == 3 and "3 imagem" in res.note  # 2 ilustrações + 1 figurinha (recortada)
    rows = {r["id"]: r for r in json.loads((v / "imagens" / "manifest.json").read_text(encoding="utf-8"))}
    assert set(rows) == {"ia-garagem", "ia-estrada", "fig-chave"} and rows["ia-garagem"]["origem"] == "ia"
    assert rows["fig-chave"]["file"] == "fig-chave.png" and rows["fig-chave"]["recorte"]["transparente"] > 0.5
    assert (v / "imagens" / rows["ia-garagem"]["file"]).read_bytes().startswith(b"\x89PNG")
    assets = load_assets(v)  # o agente de cenas lê o mesmo manifesto sem mudança
    assert assets["ia-garagem"].kind == "illustration" and assets["ia-garagem"].credit == ""


def test_rerun_neither_regenerates_nor_recharges(tmp_path):
    v = make(tmp_path)
    provider = FakeImageProvider()
    ImagensAdapter(provider)(ctx(v))
    ImagensAdapter(provider)(ctx(v))
    assert len(provider.calls) == 3


def test_edited_prompt_and_rejection_note_regenerate_only_what_changed(tmp_path):
    v = make(tmp_path)
    provider = FakeImageProvider()
    ImagensAdapter(provider)(ctx(v))
    (v / "imagens" / "prompts.md").write_text(PROMPTS.replace("entardecer", "meio-dia"), encoding="utf-8")
    ImagensAdapter(provider)(ctx(v))
    assert [c.prompt[:20] for c in provider.calls[3:]] == ["Garagem de ônibus ao"]  # só a editada
    ImagensAdapter(provider)(ctx(v, feedback=["refaça a ia-estrada: muito escura"]))
    assert len(provider.calls) == 5 and provider.calls[4].aspect == "9:16"


def test_budget_cap_blocks_before_spending(tmp_path):
    v = make(tmp_path)
    provider = FakeImageProvider()
    with pytest.raises(RuntimeError, match="teto"):
        ImagensAdapter(provider, max_images=1)(ctx(v))
    assert provider.calls == []


def test_blocked_image_keeps_the_good_ones_and_fails_the_stage(tmp_path):
    v = make(tmp_path)

    class Flaky(FakeImageProvider):
        def generate(self, request):
            if "Estrada" in request.prompt:
                raise ImageBlocked("filtro de segurança")
            return super().generate(request)

    p = Flaky()
    with pytest.raises(RuntimeError, match="ia-estrada"):
        ImagensAdapter(p)(ctx(v))
    saved = json.loads((v / "imagens" / "manifest.json").read_text(encoding="utf-8"))
    assert [r["id"] for r in saved] == ["ia-garagem", "fig-chave"]
    p2 = FakeImageProvider()  # retomada: só a que faltou é cobrada
    ImagensAdapter(p2)(ctx(v))
    assert len(p2.calls) == 1


def test_missing_prompts_and_invalid_prompts_stop_before_any_call(tmp_path):
    empty = tmp_path / "video"
    (empty / "imagens").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="prompts.md não existe"):
        ImagensAdapter(FakeImageProvider())(ctx(empty))
    v = make(tmp_path / "b", "### a · illustration · 16:9\nFachada com logo.")
    p = FakeImageProvider()
    with pytest.raises(RuntimeError, match="pede texto"):
        ImagensAdapter(p)(ctx(v))
    assert p.calls == []


# --- Gemini (transporte simulado) -----------------------------------------------------------------------------
def reply(data=b"IMG", mime="image/png", out_tokens=1290):
    part = {"inlineData": {"mimeType": mime, "data": base64.b64encode(data).decode()}}
    return {
        "candidates": [{"content": {"parts": [{"text": "ok"}, part]}}],
        "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": out_tokens},
    }


def test_gemini_request_shape_parsing_and_cost():
    seen = {}

    def transport(url, headers, body, timeout):
        seen.update(url=url, headers=headers, body=body)
        return reply(b"\x89PNGdata", out_tokens=1000)

    p = GeminiImageProvider("modelo-x", "CHAVE", transport, usd_per_mtok_out=30.0)
    r = p.generate(ImageRequest("um ônibus", "9:16"))
    assert r.data == b"\x89PNGdata" and r.extension == ".png"
    assert seen["url"].endswith("/models/modelo-x:generateContent") and "CHAVE" not in seen["url"]
    assert seen["headers"]["x-goog-api-key"] == "CHAVE"
    cfg = seen["body"]["generationConfig"]
    assert cfg["responseModalities"] == ["IMAGE"] and cfg["imageConfig"]["aspectRatio"] == "9:16"
    assert r.cost.output_tokens == 1000 and r.cost.usd == pytest.approx(0.03)


def test_gemini_without_price_reports_tokens_only():
    p = GeminiImageProvider("m", "k", lambda *a: reply(), usd_per_mtok_out=None)
    assert p.generate(ImageRequest("x")).cost.usd == 0.0


def test_gemini_retries_transient_errors_then_gives_up():
    calls = []

    def flaky(url, headers, body, timeout):
        calls.append(1)
        if len(calls) < 3:
            raise LLMError("HTTP 503 do Gemini: sobrecarga")
        return reply()

    assert GeminiImageProvider("m", "k", flaky, sleep=lambda s: None).generate(ImageRequest("x")).data
    assert len(calls) == 3

    def down(*a):
        raise LLMError("HTTP 400 do Gemini: pedido inválido")

    with pytest.raises(ImageError, match="400"):
        GeminiImageProvider("m", "k", down, sleep=lambda s: None).generate(ImageRequest("x"))


def test_gemini_blocks_and_configuration_errors(monkeypatch):
    blocked = {"promptFeedback": {"blockReason": "SAFETY"}}
    with pytest.raises(ImageBlocked, match="SAFETY"):
        GeminiImageProvider("m", "k", lambda *a: blocked).generate(ImageRequest("x"))
    text_only = {"candidates": [{"content": {"parts": [{"text": "não posso"}]}, "finishReason": "STOP"}]}
    with pytest.raises(ImageBlocked, match="STOP"):
        GeminiImageProvider("m", "k", lambda *a: text_only).generate(ImageRequest("x"))
    with pytest.raises(ImageError, match="proporção"):
        GeminiImageProvider("m", "k", lambda *a: reply()).generate(ImageRequest("x", "7:5"))
    monkeypatch.delenv("GEMINI_IMAGE_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ImageError, match="GEMINI_IMAGE_MODEL"):
        GeminiImageProvider()
    with pytest.raises(ImageError, match="GEMINI_API_KEY"):
        GeminiImageProvider("m", None, lambda *a: reply()).generate(ImageRequest("x"))
    with pytest.raises(ImageError, match="desconhecido"):
        provider_from_name("dalle")


def test_png_helper_makes_a_valid_png():
    data = png(2, 2, (255, 0, 0))
    assert data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB`\x82")


def test_cli_images_fake_runs_the_stage_and_stops_at_its_gate(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MEMORIA_LEGACY_DIR", raising=False)
    base = ["--runs-dir", str(tmp_path)]
    main([*base, "init", "demo", "--tema", "T", "--chapters", "1"])
    (tmp_path / "demo" / "video" / "imagens").mkdir(parents=True)
    (tmp_path / "demo" / "video" / "imagens" / "prompts.md").write_text(PROMPTS, encoding="utf-8")
    # avança o estado até o estágio imagens com um registro mínimo: marca os anteriores como concluídos
    from memoria_pipeline.state import Status, VideoState

    st = VideoState.load(tmp_path / "demo" / "state.yaml")
    for s in st.order[: st.order.index("imagens")]:
        rec = st.stages[s]
        for ch in st.chapters if s in ("cenas",) else []:
            rec.items.setdefault(ch, type(rec)())
        rec.status = Status.DONE
    st.save(tmp_path / "demo" / "state.yaml")
    main([*base, "run", "demo", "--images", "fake"])
    out = capsys.readouterr().out
    assert "Imagens" in out and "APROVAÇÃO" in out
    assert (tmp_path / "demo" / "video" / "imagens" / "manifest.json").exists()


def test_failed_cutout_keeps_the_raw_sticker_and_retry_does_not_pay_again(tmp_path):
    v = make(tmp_path, "### fig-x · sticker · 1:1\nUma chave sobre fundo verde, sem texto.\n")

    class NotGreen(FakeImageProvider):
        def generate(self, request):
            base = super().generate(request)  # registra a chamada
            return type(base)(png(40, 40, (200, 180, 140)), "image/png")

    p = NotGreen()
    with pytest.raises(RuntimeError, match="não é verde"):
        ImagensAdapter(p)(ctx(v))
    assert len(p.calls) == 1 and list((v / "imagens" / "brutas").glob("fig-x.png"))
    with pytest.raises(RuntimeError, match="não é verde"):
        ImagensAdapter(p)(ctx(v))
    assert len(p.calls) == 1  # o bruto guardado foi reaproveitado: nenhuma nova cobrança
    p2 = FakeImageProvider()  # rejeição no portão citando o id: gera outra figurinha
    ImagensAdapter(p2)(ctx(v, feedback=["refaça fig-x"]))
    assert len(p2.calls) == 1 and (v / "imagens" / "fig-x.png").exists()
