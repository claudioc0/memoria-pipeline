import json
import tempfile
from pathlib import Path

import pytest
from tests.test_cenas import ASSETS, FATOS, good_spec, reply, video_dir

from memoria_pipeline.adapters import StageContext
from memoria_pipeline.agents import CenasAgent, MontagemAdapter, VisualReviewFailed
from memoria_pipeline.critic import (
    Frame,
    VisualCritic,
    frame_issues,
    gap_issues,
    parse_critique,
    plan_times,
)
from memoria_pipeline.llm import FakeProvider, LLMRequest
from memoria_pipeline.scenes import load_timing, validate_scenes
from memoria_pipeline.stages import BY_ID


def resolved(spec_dict, dt=0.5):
    from tests.test_cenas import make_timing

    from memoria_pipeline.scenes import parse_spec

    return validate_scenes(parse_spec(json.dumps(spec_dict)), make_timing(dt=dt), FATOS, ASSETS)[0]


def fake_snapshot(empty_times=()):
    def snap(project: Path, times: list[float], out: Path) -> list[Frame]:
        out.mkdir(parents=True, exist_ok=True)
        frames = []
        for n, t in enumerate(times):
            png = out / f"frame-{n:02d}.png"
            png.write_bytes(b"\x89PNG fake")
            els = (
                []
                if any(abs(t - e) < 0.01 for e in empty_times)
                else [{"kind": "text", "label": "X", "selector": "#a", "box": [0.1, 0.1, 0.3, 0.3]}]
            )
            frames.append(Frame(png, t, els))
        return frames

    return snap


def test_plan_times_inside_scene():
    scenes = resolved(good_spec())
    for rs, (sid, early, full) in zip(scenes, plan_times(scenes), strict=True):
        assert sid == rs.scene.id and rs.start < early <= full < rs.end


def test_gap_issues_flags_long_solid_background_without_elements():
    spec = good_spec()
    for sc in spec["scenes"]:
        sc["beats"] = sc["beats"][:1]
    issues = gap_issues(resolved(spec, dt=2.0), max_gap=3.0)
    assert issues and all(i.code == "buraco" for i in issues)
    assert not gap_issues(resolved(good_spec()), max_gap=60)


def test_frame_issues_empty_and_out_of_frame():
    assert frame_issues("c1", Frame(Path("x"), 3, []), True)[0].code == "quadro-vazio"
    assert not frame_issues("c1", Frame(Path("x"), 3, []), False)  # foto de fundo: vazio de texto é ok
    out = [{"kind": "text", "label": "GRANDE", "box": [0.5, 0.1, 1.2, 0.3]}]
    assert frame_issues("c1", Frame(Path("x"), 3, out), True)[0].code == "fora-do-quadro"


def test_parse_critique_variants_and_errors():
    ok, probs = parse_critique('<critica>{"aprovado": true, "problemas": []}</critica>')
    assert ok and probs == []
    ok, probs = parse_critique('```json\n{"aprovado": false, "problemas": [{"cena": "a"}]}\n```')
    assert not ok and probs[0]["cena"] == "a"
    with pytest.raises(ValueError):
        parse_critique("sem json")


def critique(*problems, approved=None):
    approved = (not problems) if approved is None else approved
    return "<critica>" + json.dumps({"aprovado": approved, "problemas": list(problems)}) + "</critica>"


def test_review_sends_images_and_separates_errors_from_warnings():
    scenes = resolved(good_spec())
    sid = scenes[0].scene.id
    prov = FakeProvider(
        [
            critique(
                {"cena": sid, "gravidade": "erro", "problema": "texto cortado", "correcao": "encurtar"},
                {"cena": sid, "gravidade": "aviso", "problema": "desequilibrado", "correcao": "mover"},
            )
        ]
    )
    from memoria_pipeline.scenes import parse_spec

    spec = parse_spec(json.dumps(good_spec()))
    with tempfile.TemporaryDirectory() as d:
        rev = VisualCritic(prov, fake_snapshot()).review(Path(d), spec, scenes, Path(d) / "q")
    assert not rev.approved
    assert any("texto cortado" in i.message for i in rev.issues)
    assert any("desequilibrado" in i.message for i in rev.notes)
    req: LLMRequest = prov.requests[0]
    assert len(req.images) == len(scenes) and f"cena {sid}" in req.user


def setup_chapter(tmp_path):
    vd = video_dir(tmp_path)
    ctx = StageContext(BY_ID["cenas"], "01", "demo", vd, [])
    CenasAgent(FakeProvider([reply(good_spec())]))(ctx)
    return vd, StageContext(BY_ID["montagem"], "01", "demo", vd, [])


def test_loop_corrects_then_approves(tmp_path):
    vd, ctx = setup_chapter(tmp_path)
    fixed = good_spec()
    fixed["scenes"][0]["caption"] = ""
    critic_prov = FakeProvider(
        [
            critique({"cena": "x", "gravidade": "erro", "problema": "vazio", "correcao": "adicione"}),
            critique(),
        ]
    )
    reviser = CenasAgent(FakeProvider([reply(fixed)]))
    out = MontagemAdapter(None, VisualCritic(critic_prov, fake_snapshot()), reviser)(ctx)
    log = json.loads((vd / "capitulos" / "01" / "critica.json").read_text(encoding="utf-8"))
    assert [r["aprovado"] for r in log["rodadas"]] == [False, True]
    assert "1 correção" in out.note and out.cost.usd >= 0
    # o prompt de revisão leva o rascunho atual e a nota visual
    rp = reviser.provider.requests[0].user  # type: ignore[attr-defined]
    assert "revisão visual" in rp and "vazio" in rp and "Rascunho anterior" in rp


def test_loop_gives_up_after_max_rounds(tmp_path):
    vd, ctx = setup_chapter(tmp_path)
    bad = critique({"cena": "x", "gravidade": "erro", "problema": "ilegível", "correcao": "-"})
    reviser = CenasAgent(FakeProvider([reply(good_spec())]))
    with pytest.raises(VisualReviewFailed) as exc:
        MontagemAdapter(None, VisualCritic(FakeProvider([bad]), fake_snapshot()), reviser, max_rounds=2)(ctx)
    assert exc.value.rounds == 2
    assert (
        len(json.loads((vd / "capitulos" / "01" / "critica.json").read_text(encoding="utf-8"))["rodadas"])
        == 3
    )


def test_deterministic_error_blocks_even_when_model_approves(tmp_path):
    vd, ctx = setup_chapter(tmp_path)
    scenes_t = load_timing(vd / "capitulos" / "01" / "audio" / "timing.json")
    assert scenes_t.duracao > 0
    plan = plan_times(resolved(good_spec()))
    empty = [plan[0][2]]
    reviser = CenasAgent(FakeProvider([reply(good_spec())]))
    with pytest.raises(VisualReviewFailed, match="nada na tela"):
        MontagemAdapter(
            None, VisualCritic(FakeProvider([critique()]), fake_snapshot(empty)), reviser, max_rounds=0
        )(ctx)


def test_critic_requires_reviser():
    with pytest.raises(ValueError):
        MontagemAdapter(None, VisualCritic(None))


def test_providers_encode_images(tmp_path):
    from memoria_pipeline.llm import _anthropic_content, _gemini_parts

    img = tmp_path / "a.png"
    img.write_bytes(b"png")
    req = LLMRequest("s", "pergunta", images=(img,))
    blocks = _anthropic_content(req)
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png"
    assert blocks[-1] == {"type": "text", "text": "pergunta"}
    assert _gemini_parts(req)[0]["inlineData"]["mimeType"] == "image/png"
    assert _anthropic_content(LLMRequest("s", "só texto")) == "só texto"
