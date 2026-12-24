from pathlib import Path

import pytest

from memoria_pipeline.adapters import StageContext
from memoria_pipeline.agents import FatosAgent, FatosValidationFailed, agent_registry
from memoria_pipeline.llm import FakeProvider
from memoria_pipeline.stages import BY_ID
from memoria_pipeline.validators import FatosRules, parse_facts, validate_fatos

DOSSIE = """A empresa foi vendida em setembro de 2011 por cerca de R$ 400 milhões
ao grupo comprador1. Em 1935, segundo a tradição oral, quatro ônibus usados
faziam a rota até Aparecida. Não há prova documental primária dessa data."""

GOOD = """# Fatos — Demo

## Linha do tempo
- [F01] A empresa foi vendida em 2011 por cerca de R$ 400 milhões. «vendida em setembro de 2011 por cerca de R$ 400 milhões» (fonte: dossiê, nota 1)
- [F02] A rota até Aparecida era feita com ônibus usados. «quatro ônibus usados faziam a rota até Aparecida» (fonte: dossiê)

## Divergências
- [F03] O dossiê diz que não há prova documental da data. «Não há prova documental primária dessa data» (fonte: dossiê)

## Não confirmado
- [N01] Que a rota começou em 1935. «Em 1935, segundo a tradição oral, quatro ônibus» (fonte: tradição oral)

## Tese
A marca sobreviveu a vendas e lendas. Resta provar a origem.
"""
RULES = FatosRules(min_facts=3)


def codes(issues):
    return {i.code for i in issues}


def test_good_fatos_pass_and_roteiro_can_read_them():
    assert [i for i in validate_fatos(GOOD, DOSSIE, RULES) if i.severity == "error"] == []
    assert set(parse_facts(GOOD)) == {"F01", "F02", "F03"}  # N01 não é citável pelo roteiro


def test_invented_quote_is_rejected():
    bad = GOOD.replace("vendida em setembro de 2011", "vendida em outubro de 2012")
    assert "fato-trecho" in codes(validate_fatos(bad, DOSSIE, RULES))


def test_number_must_appear_in_the_quote():
    bad = GOOD.replace("por cerca de R$ 400 milhões. «", "por cerca de R$ 500 milhões. «")
    assert "fato-numero" in codes(validate_fatos(bad, DOSSIE, RULES))


def test_quote_survives_pdf_line_breaks_and_punctuation():
    ok = GOOD.replace("«quatro ônibus usados faziam a rota", "«quatro ônibus, usados  faziam a rota")
    assert "fato-trecho" not in codes(validate_fatos(ok, DOSSIE, RULES))


def test_missing_source_format_and_short_quote():
    assert "fato-formato" in codes(validate_fatos(GOOD.replace("(fonte: dossiê)", ""), DOSSIE, RULES))
    short = GOOD.replace("«vendida em setembro de 2011 por cerca de R$ 400 milhões»", "«vendida em 2011»")
    assert "fato-trecho" in codes(validate_fatos(short, DOSSIE, RULES))


def test_unconfirmed_must_use_n_and_sections_required():
    bad = GOOD.replace("[N01]", "[F04]")
    assert "secao" in codes(validate_fatos(bad, DOSSIE, RULES))
    assert "secao" in codes(validate_fatos(GOOD.replace("## Divergências", "## Outra"), DOSSIE, RULES))


def test_thesis_limits_and_min_facts():
    long = GOOD.replace("A marca sobreviveu a vendas e lendas. Resta provar a origem.", "Uma. Duas. Três.")
    assert "tese" in codes(validate_fatos(long, DOSSIE, RULES))
    assert "fatos" in codes(validate_fatos(GOOD, DOSSIE, FatosRules(min_facts=10)))


def reply(md: str) -> str:
    return f"<fatos>\n{md}\n</fatos>"


def ctx(tmp_path: Path, feedback=None) -> StageContext:
    (tmp_path / "pesquisa").mkdir()
    (tmp_path / "pesquisa" / "dossie.md").write_text(DOSSIE, encoding="utf-8")
    return StageContext(BY_ID["fatos"], None, "demo", tmp_path, feedback or [])


def test_agent_writes_fatos_and_report(tmp_path):
    result = FatosAgent(FakeProvider([reply(GOOD)]), RULES)(ctx(tmp_path))
    assert (tmp_path / "pesquisa" / "fatos.md").read_text(encoding="utf-8").startswith("# Fatos")
    assert "3 fatos" in result.note and result.cost is not None


def test_rejected_version_goes_with_the_note(tmp_path):
    c = ctx(tmp_path, ["faltou o preço"])
    (tmp_path / "pesquisa" / "fatos.md").write_text("fatos rejeitados", encoding="utf-8")
    provider = FakeProvider([reply(GOOD)])
    FatosAgent(provider, RULES)(c)
    user = provider.requests[0].user
    assert "faltou o preço" in user and "fatos rejeitados" in user


def test_agent_retries_with_problems_then_gives_up_keeping_draft(tmp_path):
    bad = GOOD.replace("vendida em setembro de 2011", "vendida em outubro de 2012")
    provider = FakeProvider([reply(bad), reply(GOOD)])
    FatosAgent(provider, RULES)(ctx(tmp_path))
    assert "fato-trecho" in provider.requests[1].user and "Rascunho anterior" in provider.requests[1].user

    other = tmp_path / "b"
    other.mkdir()
    prov2 = FakeProvider([reply(bad)])
    with pytest.raises(FatosValidationFailed):
        FatosAgent(prov2, RULES, max_attempts=2)(ctx(other))
    assert (other / "pesquisa" / "fatos.rascunho.md").exists() and not (
        other / "pesquisa" / "fatos.md"
    ).exists()


def test_missing_dossie_and_registry(tmp_path):
    c = StageContext(BY_ID["fatos"], None, "demo", tmp_path, [])
    with pytest.raises(FileNotFoundError):
        FatosAgent(FakeProvider(["x"]), RULES)(c)
    assert {"fatos", "roteiro"} <= set(agent_registry(FakeProvider(["x"])))


def test_dossie_in_cp1252_is_readable(tmp_path):
    (tmp_path / "pesquisa").mkdir()
    (tmp_path / "pesquisa" / "dossie.md").write_bytes(DOSSIE.encode("cp1252"))
    FatosAgent(FakeProvider([reply(GOOD)]), RULES)(StageContext(BY_ID["fatos"], None, "d", tmp_path, []))
    assert (tmp_path / "pesquisa" / "fatos.md").exists()
