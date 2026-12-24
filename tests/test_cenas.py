import json
from pathlib import Path

import pytest

from memoria_pipeline.adapters import StageContext
from memoria_pipeline.agents import CenasAgent, MontagemAdapter, ScenesValidationFailed
from memoria_pipeline.compiler import compile_chapter
from memoria_pipeline.layout import frame_problems, place
from memoria_pipeline.llm import FakeProvider
from memoria_pipeline.scenes import (
    Asset,
    SceneRules,
    Timing,
    Word,
    find_anchor,
    parse_spec,
    validate_scenes,
)
from memoria_pipeline.stages import BY_ID

NARRATION = (
    "Em mil novecentos e setenta e sete a empresa foi vendida. "
    "O novo dono repintou a frota de vermelho. Mas manteve o nome antigo. "
    "Quatro ônibus usados faziam a rota até Aparecida. A estrada era de terra. "
    "Anos depois a empresa cresceu muito."
)
FATOS = "# Fatos — Demo\n- [F01] Em 1977 a empresa foi vendida. «Em 1977 a empresa foi vendida» (fonte: x)\n- [F02] O dono repintou a frota.\n"
ASSETS = {
    "foto-onibus": Asset("foto-onibus", "photo", "onibus.jpg", "Fulano, CC BY 2.0"),
    "ia-garagem": Asset("ia-garagem", "illustration", "garagem.png"),
    "fig-chave": Asset("fig-chave", "sticker", "chave.png"),
}


def make_timing(text: str = NARRATION, dt: float = 0.5) -> Timing:
    words = text.split()
    return Timing(
        duracao=len(words) * dt,
        palavras=[Word(palavra=w, inicio=i * dt, fim=(i + 1) * dt) for i, w in enumerate(words)],
    )


def good_spec() -> dict:
    return {
        "chapter": "01",
        "scenes": [
            {
                "id": "c01-venda",
                "starts_at": "",
                "background": {"kind": "solid", "tone": "noite"},
                "camera": "zoom_in",
                "beats": [
                    {"at": "mil novecentos", "kind": "number", "text": "1977", "emphasis": "accent"},
                    {"at": "vendida", "kind": "icon", "asset": "coin"},
                ],
                "facts": ["F01"],
            },
            {
                "id": "c02-cor",
                "starts_at": "O novo dono",
                "background": {"kind": "photo", "asset": "foto-onibus"},
                "camera": "pan_left",
                "beats": [{"at": "vermelho", "kind": "text", "text": "DE VERMELHO", "emphasis": "alert"}],
                "caption": "Fulano, CC BY 2.0",
                "facts": ["F02"],
            },
            {
                "id": "c03-nome",
                "starts_at": "Mas manteve",
                "background": {"kind": "illustration", "asset": "ia-garagem"},
                "camera": "zoom_out",
                "beats": [{"at": "nome antigo", "kind": "stamp", "text": "MESMO NOME"}],
                "caption": "ILUSTRAÇÃO · garagem",
                "facts": ["F02"],
            },
            {
                "id": "c04-rota",
                "starts_at": "Quatro ônibus usados",
                "background": {"kind": "solid", "tone": "terra"},
                "camera": "zoom_in",
                "beats": [{"at": "rota", "kind": "sticker", "asset": "fig-chave"}],
                "facts": ["F01"],
            },
            {
                "id": "c05-fim",
                "starts_at": "Anos depois",
                "background": {"kind": "solid", "tone": "papel"},
                "camera": "pan_right",
                "beats": [{"at": "cresceu", "kind": "text", "text": "CRESCEU"}],
                "facts": ["F01"],
            },
        ],
    }


def spec_with(**changes):
    d = good_spec()
    for k, v in changes.items():
        d["scenes"][int(k[1:])] = {**d["scenes"][int(k[1:])], **v}
    return parse_spec(json.dumps(d))


def codes(issues):
    return {i.code for i in issues if i.severity == "error"}


def test_anchor_ignores_case_accents_and_punctuation_and_respects_cursor():
    t = make_timing()
    assert find_anchor(t, "MIL novecentos") == 1
    assert find_anchor(t, "onibus usados") == find_anchor(t, "ônibus usados")
    first = find_anchor(t, "a empresa")
    assert find_anchor(t, "a empresa", first + 1) != first


def test_parse_spec_accepts_fence_and_rejects_unknown_fields_and_bad_ids():
    raw = json.dumps(good_spec())
    assert parse_spec(f"<cenas>\n```json\n{raw}\n```\n</cenas>").scenes
    bad = good_spec()
    bad["scenes"][0]["extra"] = 1
    with pytest.raises(ValueError, match="fora do schema"):
        parse_spec(json.dumps(bad))
    bad = good_spec()
    bad["scenes"][0]["id"] = "Cena 1!"
    with pytest.raises(ValueError, match="schema"):
        parse_spec(json.dumps(bad))


def test_good_spec_validates_and_resolves_times_from_words():
    resolved, issues = validate_scenes(parse_spec(json.dumps(good_spec())), make_timing(), FATOS, ASSETS)
    assert [i for i in issues if i.severity == "error"] == []
    assert (
        resolved[0].start == 0.0
        and resolved[1].start == make_timing().palavras[find_anchor(make_timing(), "O novo dono")].inicio
    )
    assert resolved[-1].end == make_timing().duracao
    assert resolved[0].beats[1].t > resolved[0].beats[0].t  # na ordem em que as palavras são ditas


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"c1": {"starts_at": "palavra que não existe"}}, "ancora"),
        ({"c0": {"beats": [{"at": "mil novecentos", "kind": "number", "text": "1999"}]}}, "numero"),
        ({"c0": {"beats": [{"at": "vendida", "kind": "icon", "asset": "foguete"}]}}, "asset"),
        ({"c1": {"background": {"kind": "photo", "asset": "nao-existe"}}}, "asset"),
        ({"c2": {"caption": "garagem"}}, "legenda"),
        ({"c1": {"caption": "", "background": {"kind": "photo", "asset": "foto-onibus"}}}, None),
        ({"c3": {"beats": [{"at": "rota", "kind": "sticker", "asset": "ia-garagem"}]}}, "asset"),
        ({"c4": {"facts": ["F99"]}}, "fatos"),
        (
            {
                "c0": {
                    "beats": [
                        {
                            "at": "mil novecentos",
                            "kind": "text",
                            "text": "UM TEXTO MUITO MAIS LONGO QUE O PERMITIDO",
                        }
                    ]
                }
            },
            "texto",
        ),
        ({"c0": {"camera": "none", "beats": []}}, "movimento"),
        ({"c0": {"beats": [{"at": "vermelho", "kind": "text", "text": "X"}]}}, "ancora"),  # fora da cena
    ],
)
def test_validation_errors(changes, code):
    _, issues = validate_scenes(spec_with(**changes), make_timing(), FATOS, ASSETS)
    if code is None:
        assert "legenda" not in codes(issues)  # foto com crédito no manifesto dispensa legenda
    else:
        assert code in codes(issues)


def test_scene_duration_limits_and_text_only_variety():
    _, issues = validate_scenes(parse_spec(json.dumps(good_spec())), make_timing(dt=3.0), FATOS, ASSETS)
    assert "duracao" in codes(issues)
    d = good_spec()
    for s in d["scenes"]:
        s["background"] = {"kind": "solid", "tone": "noite"}
        s["beats"] = [b for b in s["beats"] if b["kind"] in ("text", "number", "stamp")] or [
            {"at": s["starts_at"] or "Em mil", "kind": "text", "text": "X"}
        ]
        s["caption"] = ""
    _, issues = validate_scenes(parse_spec(json.dumps(d)), make_timing(), FATOS, ASSETS)
    assert "variedade" in codes(issues)


def test_frame_check_flags_overflow_and_overlap():
    assert frame_problems(place([("text", "CURTO"), ("number", "1977")])) == []
    assert frame_problems(place([("text", "X" * 60)]))
    many = place(
        [
            ("text", "UM"),
            ("text", "DOIS"),
            ("text", "TRES"),
            ("text", "QUATRO"),
            ("text", "CINCO"),
            ("text", "SEIS"),
            ("number", "1977"),
        ]
    )
    assert any("quadro" in p for p in frame_problems(many))


def compile_to(tmp: Path, spec=None):
    out = tmp / "out"
    img = tmp / "imgs"
    img.mkdir(exist_ok=True)
    for a in ASSETS.values():
        (img / a.file).write_bytes(b"x")
    spec = spec or parse_spec(json.dumps(good_spec()))
    return compile_chapter(spec, make_timing(), ASSETS, FATOS, out, asset_root=img), out


def test_compiler_writes_a_hyperframes_project(tmp_path):
    res, out = compile_to(tmp_path)
    index = (out / "index.html").read_text(encoding="utf-8")
    assert index.count('data-composition-src="') == 5 and 'data-composition-id="main"' in index
    scene = (out / "compositions" / "c01-venda.html").read_text(encoding="utf-8")
    assert 'window.__timelines["c01-venda"]' in scene and "1977" in scene and "League Gothic" in scene
    assert (out / "assets" / "img" / "onibus.jpg").exists() and (out / "package.json").exists()
    assert res.scenes[0]["inicio"] == 0.0 and len(res.scenes) == 5


def test_compiler_is_deterministic_and_never_trusts_the_spec(tmp_path):
    _, a = compile_to(tmp_path / "a") if (tmp_path / "a").mkdir() is None else (None, None)
    (tmp_path / "b").mkdir()
    _, b = compile_to(tmp_path / "b")
    for name in ("index.html", "compositions/c03-nome.html", "plano.json"):
        assert (a / name).read_bytes() == (b / name).read_bytes()
    with pytest.raises(ValueError, match="spec inválida"):
        compile_chapter(
            spec_with(c0={"beats": [{"at": "vendida", "kind": "icon", "asset": "foguete"}]}),
            make_timing(),
            ASSETS,
            FATOS,
            tmp_path / "x",
        )


def test_first_beat_at_time_zero_is_visible_from_the_first_frame(tmp_path):
    d = good_spec()
    d["scenes"][0]["beats"] = [{"at": "Em mil", "kind": "text", "text": "1977"}]
    _, out = compile_to(tmp_path, parse_spec(json.dumps(d)))
    first = (out / "compositions" / "c01-venda.html").read_text(encoding="utf-8")
    assert 'A.hold("#c01-venda-b1", 0.0)' in first
    other = (out / "compositions" / "c05-fim.html").read_text(encoding="utf-8")
    assert "A.hold(" not in other.split("const A")[1].split("window.__timelines")[0].replace("hold:", "")


def video_dir(tmp_path: Path) -> Path:
    chap = tmp_path / "capitulos" / "01" / "audio"
    chap.mkdir(parents=True)
    t = make_timing()
    (chap / "timing.json").write_text(
        json.dumps({"duracao": t.duracao, "palavras": [w.model_dump() for w in t.palavras]}), encoding="utf-8"
    )
    (tmp_path / "pesquisa").mkdir()
    (tmp_path / "pesquisa" / "fatos.md").write_text(FATOS, encoding="utf-8")
    (tmp_path / "imagens").mkdir()
    (tmp_path / "imagens" / "manifest.json").write_text(
        json.dumps([a.__dict__ for a in ASSETS.values()]), encoding="utf-8"
    )
    for a in ASSETS.values():
        (tmp_path / "imagens" / a.file).write_bytes(b"x")
    return tmp_path


def reply(d: dict) -> str:
    return f"<cenas>{json.dumps(d)}</cenas>"


def test_agent_writes_validated_spec_and_montagem_compiles_it(tmp_path):
    vd = video_dir(tmp_path)
    ctx = StageContext(BY_ID["cenas"], "01", "demo", vd, [])
    result = CenasAgent(FakeProvider([reply(good_spec())]))(ctx)
    assert (vd / "capitulos" / "01" / "cenas.json").exists() and "5 cenas" in result.note
    mont = MontagemAdapter()(StageContext(BY_ID["montagem"], "01", "demo", vd, []))
    assert (
        "5 cenas compiladas" in mont.note and (vd / "capitulos" / "01" / "composicao" / "index.html").exists()
    )


def test_rejected_scenes_go_with_the_note(tmp_path):
    vd = video_dir(tmp_path)
    (vd / "capitulos" / "01" / "cenas.json").write_text('{"versao": "rejeitada"}', encoding="utf-8")
    provider = FakeProvider([reply(good_spec())])
    CenasAgent(provider)(StageContext(BY_ID["cenas"], "01", "demo", vd, ["menos texto"]))
    user = provider.requests[0].user
    assert "menos texto" in user and '{"versao": "rejeitada"}' in user


def test_agent_retries_with_issues_and_gives_up_keeping_the_draft(tmp_path):
    vd = video_dir(tmp_path)
    bad = good_spec()
    bad["scenes"][0]["beats"][0]["text"] = "1999"
    provider = FakeProvider([reply(bad), reply(good_spec())])
    CenasAgent(provider)(StageContext(BY_ID["cenas"], "01", "demo", vd, []))
    assert "numero" in provider.requests[1].user and "Rascunho anterior" in provider.requests[1].user
    (vd / "capitulos" / "01" / "cenas.json").unlink()
    with pytest.raises(ScenesValidationFailed):
        CenasAgent(FakeProvider([reply(bad)]), max_attempts=2)(
            StageContext(BY_ID["cenas"], "01", "demo", vd, [])
        )
    assert (vd / "capitulos" / "01" / "cenas.rascunho.json").exists() and not (
        vd / "capitulos" / "01" / "cenas.json"
    ).exists()


def test_agent_needs_timing_and_montagem_check_failure_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        CenasAgent(FakeProvider(["x"]))(StageContext(BY_ID["cenas"], "01", "demo", tmp_path, []))
    vd = video_dir(tmp_path)
    CenasAgent(FakeProvider([reply(good_spec())]))(StageContext(BY_ID["cenas"], "01", "demo", vd, []))
    with pytest.raises(RuntimeError, match="check falhou"):
        MontagemAdapter(checker=lambda p: (False, "erro de lint"))(
            StageContext(BY_ID["montagem"], "01", "demo", vd, [])
        )
    assert (
        "check ok"
        in MontagemAdapter(checker=lambda p: (True, ""))(
            StageContext(BY_ID["montagem"], "01", "demo", vd, [])
        ).note
    )


def test_rules_are_configurable():
    _, issues = validate_scenes(
        parse_spec(json.dumps(good_spec())), make_timing(dt=3.0), FATOS, ASSETS, SceneRules(max_scene=100)
    )
    assert "duracao" not in codes(issues)
