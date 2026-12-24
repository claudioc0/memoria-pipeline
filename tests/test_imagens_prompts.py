import json

import pytest

from memoria_pipeline import evals
from memoria_pipeline.adapters import StageContext
from memoria_pipeline.agents import ImagePromptsAgent, ImagePromptsFailed, agent_registry
from memoria_pipeline.agents.imagens_prompts import ImagePromptRules, parse_reply, validate_prompts
from memoria_pipeline.imagens import ImagensAdapter
from memoria_pipeline.images import FakeImageProvider
from memoria_pipeline.llm import FakeProvider
from memoria_pipeline.stages import BY_ID

CHAPTERS = {1, 2}


def block(ch, ill=2, stk=2, prefix=""):
    out = [f"## Capítulo {ch:02d}"]
    for i in range(ill):
        out += [
            f"### ia-{prefix}c{ch}-{i} · illustration · 16:9",
            "Garagem antiga ao entardecer, ilustração editorial, sem texto.",
        ]
    for i in range(stk):
        out += [
            f"### fig-{prefix}c{ch}-{i} · sticker · 1:1",
            "Uma chave antiga sobre fundo verde chapado, sem texto.",
        ]
    return "\n".join(out)


GOOD = block(1) + "\n" + block(2)


def reply(text):
    return f"<prompts>\n{text}\n</prompts>"


def codes(issues):
    return {i.code for i in issues}


def test_good_prompts_pass():
    assert validate_prompts(GOOD, CHAPTERS) == []


@pytest.mark.parametrize(
    ("text", "code", "fragment"),
    [
        (block(1), "cobertura", "capítulo 2"),
        (block(1, ill=1) + "\n" + block(2), "cobertura", "ilustração"),
        (block(1, stk=1) + "\n" + block(2), "cobertura", "figurinha"),
        (GOOD + "\n" + block(3, prefix="x"), "capitulo", "capítulo 3 não existe"),
        ("### ia-solto · illustration · 16:9\nCena, sem texto.\n" + GOOD, "capitulo", "fora de um"),
        (GOOD.replace("fundo verde chapado", "fundo branco", 1), "figurinha", "fundo verde"),
        (GOOD.replace("### fig-c1-0 · sticker · 1:1", "### fig-c1-0 · sticker · 16:9"), "figurinha", "1:1"),
        (
            GOOD.replace(
                "Garagem antiga ao entardecer, ilustração editorial, sem texto.",
                "Fachada com o logotipo da empresa.",
                1,
            ),
            "prompt",
            "pede texto",
        ),
    ],
)
def test_validator_catches_each_rule(text, code, fragment):
    issues = validate_prompts(text, CHAPTERS)
    assert any(i.code == code and fragment in i.line() for i in issues), [i.line() for i in issues]


def test_total_cap_matches_the_stage_budget():
    issues = validate_prompts(GOOD, CHAPTERS, ImagePromptRules(max_images=3))
    assert "custo" in codes(issues)


def test_parse_reply_requires_the_block():
    assert parse_reply("antes <prompts>\nx\n</prompts> depois") == "x\n"
    with pytest.raises(ValueError, match="<prompts>"):
        parse_reply("sem bloco")


def make(tmp_path, with_style=False):
    v = tmp_path / "video"
    (v / "pesquisa").mkdir(parents=True)
    (v / "pesquisa" / "fatos.md").write_text(evals.FATOS, encoding="utf-8")
    (v / "roteiro.md").write_text(evals.ROTEIRO, encoding="utf-8")
    if with_style:
        (v / "imagens").mkdir()
        (v / "imagens" / "estilo.md").write_text("Sempre sépia e vermelho.", encoding="utf-8")
    return v


def ctx(v, feedback=()):
    return StageContext(BY_ID["imagens_prompts"], None, "demo", v, list(feedback))


def test_agent_writes_prompts_that_the_images_stage_consumes(tmp_path):
    v = make(tmp_path)
    provider = FakeProvider([reply(GOOD)])
    res = ImagePromptsAgent(provider)(ctx(v))
    assert "1 tentativa" in res.note and "4 ilustrações, 4 figurinhas" in res.note
    assert "imagens/prompts.md" in res.artifacts
    # cadeia inteira: o arquivo escrito pelo agente é aceito pelo estágio de imagens sem mudança
    img = FakeImageProvider()
    ImagensAdapter(img)(StageContext(BY_ID["imagens"], None, "demo", v))
    assert len(img.calls) == 8  # 4 ilustrações + 4 figurinhas (recortadas)
    assert (v / "imagens" / "manifest.json").exists()


def test_agent_corrects_with_the_draft_and_the_problems(tmp_path):
    v = make(tmp_path)
    bad = GOOD.replace("fundo verde chapado", "fundo branco", 1)
    provider = FakeProvider([reply(bad), reply(GOOD)])
    ImagePromptsAgent(provider)(ctx(v))
    assert len(provider.requests) == 2
    retry = provider.requests[1].user
    assert "fundo branco" in retry and "fundo verde" in retry  # rascunho + problema apontado
    assert json.loads((v / "imagens" / "prompts.validacao.json").read_text(encoding="utf-8"))["tentativas"][
        0
    ]["problemas"]


def test_exhausted_attempts_keep_the_draft_and_do_not_write_prompts_md(tmp_path):
    v = make(tmp_path)
    with pytest.raises(ImagePromptsFailed, match="capítulo 2"):
        ImagePromptsAgent(FakeProvider([reply(block(1))]), max_attempts=2)(ctx(v))
    assert (v / "imagens" / "prompts.rascunho.md").exists()
    assert not (v / "imagens" / "prompts.md").exists()


def test_feedback_and_style_guide_reach_the_model(tmp_path):
    v = make(tmp_path, with_style=True)
    provider = FakeProvider([reply(GOOD)])
    ImagePromptsAgent(provider)(ctx(v, feedback=["menos escuro"]))
    user = provider.requests[0].user
    assert "menos escuro" in user and "Sempre sépia e vermelho." in user
    assert "<!-- F" not in user  # citações do roteiro não vão para o gerador


def test_rejected_prompts_go_with_the_note(tmp_path):
    v = make(tmp_path, with_style=True)
    (v / "imagens" / "prompts.md").write_text("prompts rejeitados", encoding="utf-8")
    provider = FakeProvider([reply(GOOD)])
    ImagePromptsAgent(provider)(ctx(v, feedback=["menos escuro"]))
    assert "prompts rejeitados" in provider.requests[0].user


def test_missing_inputs_fail_clearly(tmp_path):
    empty = tmp_path / "video"
    empty.mkdir()
    with pytest.raises(FileNotFoundError, match="roteiro"):
        ImagePromptsAgent(FakeProvider(["x"]))(ctx(empty))
    (empty / "roteiro.md").write_text("sem capítulos aqui\n", encoding="utf-8")
    with pytest.raises(ValueError, match="capítulos"):
        ImagePromptsAgent(FakeProvider(["x"]))(ctx(empty))


def test_registered_with_the_other_agents():
    assert "imagens_prompts" in agent_registry(FakeProvider(["x"]))
