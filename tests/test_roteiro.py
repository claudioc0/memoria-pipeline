from pathlib import Path

import pytest

from memoria_pipeline.adapters import StageContext
from memoria_pipeline.agents import RoteiroAgent, ValidationFailed
from memoria_pipeline.agents.roteiro import parse_reply
from memoria_pipeline.llm import AnthropicProvider, FakeProvider, LLMError
from memoria_pipeline.stages import BY_ID
from memoria_pipeline.validators import RoteiroRules, validate_roteiro

FATOS = """# Fatos
- [F01] A empresa foi fundada em 1935 com quatro ônibus usados.
- [F02] Em 1977 um novo dono repintou a frota de vermelho.
"""
RULES = RoteiroRules(min_words=20, max_words=400, min_cited_words=5)

GOOD = """## Capítulo 1 — Começo

Mil novecentos e trinta e cinco. Quatro ônibus usados e uma estrada de terra. [pausa 0.8] Quem fundou tudo isso? <!-- F01 -->

> CENA: estrada de terra

## Capítulo 2 — A virada

Em setenta e sete, o novo dono pintou a frota inteira de vermelho. [pausa 1.0] Mas manteve o nome antigo da empresa. <!-- F02 -->
"""


def codes(issues):
    return {i.code for i in issues}


def test_good_script_has_no_blocking_issues():
    assert [i for i in validate_roteiro(GOOD, FATOS, RULES) if i.severity == "error"] == []


def test_pause_cutting_a_sentence_is_flagged():
    bad = GOOD.replace(
        "Quatro ônibus usados e uma estrada de terra. [pausa 0.8]",
        "Quatro ônibus usados e [pausa 0.8] uma estrada.",
    )
    assert "frase-inteira" in codes(validate_roteiro(bad, FATOS, RULES))


def test_unknown_fact_and_missing_citation():
    bad = GOOD.replace("F02", "F99")
    assert "fatos" in codes(validate_roteiro(bad, FATOS, RULES))
    uncited = GOOD.replace(" <!-- F01 -->", "")
    assert "fatos" in codes(validate_roteiro(uncited, FATOS, RULES))


def test_tts_and_forbidden_and_digits():
    bad = GOOD.replace("Quem fundou", "A S.A. E Encol fundou 3 vezes. Quem fundou")
    found = validate_roteiro(
        bad, FATOS, RoteiroRules(min_words=20, max_words=400, min_cited_words=5, forbidden_terms=("estrada",))
    )
    msgs = " ".join(i.message for i in found)
    assert "Encóu" in msgs and "S.A." in msgs and "estrada" in msgs
    assert any(i.severity == "warning" and "numerais" in i.message for i in found)


def test_chapter_without_pause_and_reveal_term():
    bad = GOOD.replace("[pausa 1.0] ", "")
    assert "pausas" in codes(validate_roteiro(bad, FATOS, RULES))
    rules = RoteiroRules(min_words=20, max_words=400, min_cited_words=5, reveal_terms=("vermelho",))
    assert "pausas" in codes(validate_roteiro(GOOD, FATOS, rules))


def test_first_minute_needs_question_and_pause():
    no_q = GOOD.replace("Quem fundou tudo isso?", "Quem fundou tudo isso.")
    assert "primeiro-minuto" in codes(validate_roteiro(no_q, FATOS, RULES))


def test_word_count_bounds():
    assert "contagem" in codes(validate_roteiro(GOOD, FATOS, RoteiroRules(min_words=500)))


def test_parse_reply_requires_roteiro_block():
    with pytest.raises(ValueError):
        parse_reply("sem blocos")
    title, body = parse_reply(f"<titulo>Por que sumiu?</titulo><roteiro>{GOOD}</roteiro>")
    assert title == "Por que sumiu?" and body.startswith("## Capítulo 1")


def reply(script: str) -> str:
    return f"<titulo>Como a empresa virou vermelha?</titulo>\n<roteiro>\n{script}\n</roteiro>"


def ctx(tmp_path: Path, feedback=None) -> StageContext:
    (tmp_path / "pesquisa").mkdir()
    (tmp_path / "pesquisa" / "fatos.md").write_text(FATOS, encoding="utf-8")
    return StageContext(BY_ID["roteiro"], None, "demo", tmp_path, feedback or [])


def test_agent_writes_clean_script_title_and_traceability(tmp_path):
    (tmp_path / "roteiro.md").write_text("---\nvoz: X\n---\n\nvelho\n", encoding="utf-8")
    provider = FakeProvider([reply(GOOD)])
    result = RoteiroAgent(provider, RULES)(ctx(tmp_path))
    text = (tmp_path / "roteiro.md").read_text(encoding="utf-8")
    assert text.startswith("---\nvoz: X\n---") and "<!--" not in text and "[pausa 0.8]" in text
    assert (tmp_path / "titulo.txt").read_text(encoding="utf-8").strip().endswith("vermelha?")
    assert '"F02"' in (tmp_path / "roteiro.fatos.json").read_text(encoding="utf-8")
    assert result.cost and result.cost.usd >= 0 and "1 tentativa" in result.note


def test_agent_retries_with_issues_then_succeeds(tmp_path):
    bad = GOOD.replace("[pausa 0.8] ", "")  # capítulo 1 sem pausa
    provider = FakeProvider([reply(bad), reply(GOOD)])
    result = RoteiroAgent(provider, RULES)(ctx(tmp_path))
    assert len(provider.requests) == 2 and "2 tentativa" in result.note
    assert "pausas" in provider.requests[1].user and "Rascunho anterior" in provider.requests[1].user


def test_agent_fails_after_max_attempts_and_keeps_draft(tmp_path):
    bad = GOOD.replace("<!-- F01 -->", "")
    provider = FakeProvider([reply(bad)])
    with pytest.raises(ValidationFailed) as exc:
        RoteiroAgent(provider, RULES, max_attempts=2)(ctx(tmp_path))
    assert len(provider.requests) == 2 and "fatos" in str(exc.value)
    assert (tmp_path / "roteiro.rascunho.md").exists() and not (tmp_path / "roteiro.md").exists()


def test_human_feedback_reaches_the_prompt(tmp_path):
    provider = FakeProvider([reply(GOOD)])
    RoteiroAgent(provider, RULES)(ctx(tmp_path, ["abertura fraca"]))
    assert "abertura fraca" in provider.requests[0].user


def test_rejected_version_goes_with_the_note_and_keeps_the_title(tmp_path):
    bad = GOOD.replace("[pausa 0.8] ", "")
    c = ctx(tmp_path, ["mantenha o título"])
    (tmp_path / "roteiro.md").write_text("---\nvoz: X\n---\n\nTexto rejeitado.\n", encoding="utf-8")
    (tmp_path / "titulo.txt").write_text("Título que fica?\n", encoding="utf-8")
    provider = FakeProvider([reply(bad), reply(GOOD)])
    RoteiroAgent(provider, RULES)(c)
    first, second = (r.user for r in provider.requests)
    assert (
        "Texto rejeitado." in first and "<titulo>Título que fica?</titulo>" in first and "voz: X" not in first
    )
    # na correção vale o rascunho novo, com o título que ele trouxe
    assert "Texto rejeitado." not in second and "<titulo>Como a empresa virou vermelha?</titulo>" in second


def test_first_run_does_not_send_a_leftover_script(tmp_path):
    (tmp_path / "roteiro.md").write_text("sobra antiga", encoding="utf-8")
    provider = FakeProvider([reply(GOOD)])
    RoteiroAgent(provider, RULES)(ctx(tmp_path))
    assert "sobra antiga" not in provider.requests[0].user


def test_missing_fatos_is_a_clear_error(tmp_path):
    c = StageContext(BY_ID["roteiro"], None, "demo", tmp_path, [])
    with pytest.raises(FileNotFoundError):
        RoteiroAgent(FakeProvider(["x"]), RULES)(c)


def test_proibidos_md_is_applied(tmp_path):
    (tmp_path / "proibidos.md").write_text(
        "## Proibido\n- prosa que não é termo\n- termos: estrada, ponte\n", encoding="utf-8"
    )
    with pytest.raises(ValidationFailed):
        RoteiroAgent(FakeProvider([reply(GOOD)]), RULES, max_attempts=1)(ctx(tmp_path))


def test_cost_is_priced_from_usage():
    class Msg:
        stop_reason, model = "end_turn", "claude-opus-5-5"
        content = (type("B", (), {"type": "text", "text": "oi"})(),)
        usage = type("U", (), {"input_tokens": 1_000_000, "output_tokens": 100_000})()

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return Msg()

    client = type("C", (), {"messages": type("M", (), {"stream": staticmethod(lambda **kw: Stream())})()})()
    resp = AnthropicProvider(client=client).complete(
        __import__("memoria_pipeline.llm", fromlist=["LLMRequest"]).LLMRequest("s", "u")
    )
    assert resp.cost().usd == pytest.approx(4.0 + 2.0)


def test_refusal_and_truncation_raise():
    class Msg:
        stop_reason, model, content = "refusal", "claude-opus-5-5", ()
        usage = type("U", (), {"input_tokens": 1, "output_tokens": 1})()

    class Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return Msg()

    client = type("C", (), {"messages": type("M", (), {"stream": staticmethod(lambda **kw: Stream())})()})()
    from memoria_pipeline.llm import LLMRequest

    with pytest.raises(LLMError):
        AnthropicProvider(client=client).complete(LLMRequest("s", "u"))


def _gemini(responses, **kw):
    from memoria_pipeline.llm import GeminiProvider

    calls = []

    def transport(url, headers, body, timeout):
        calls.append((url, headers, body))
        r = responses[min(len(calls) - 1, len(responses) - 1)]
        if isinstance(r, Exception):
            raise r
        return r

    return GeminiProvider(model="m-x", api_key="k", transport=transport, sleep=lambda s: None, **kw), calls


OK = {
    "candidates": [{"content": {"parts": [{"text": "ola "}, {"text": "mundo"}]}, "finishReason": "STOP"}],
    "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 4, "thoughtsTokenCount": 6},
}


def test_gemini_request_shape_and_parsing():
    from memoria_pipeline.llm import LLMRequest

    prov, calls = _gemini([OK])
    resp = prov.complete(LLMRequest("sis", "usr", max_tokens=99))
    url, headers, body = calls[0]
    assert url.endswith("/models/m-x:generateContent") and "k" not in url
    assert headers["x-goog-api-key"] == "k"
    assert (
        body["systemInstruction"]["parts"][0]["text"] == "sis"
        and body["generationConfig"]["maxOutputTokens"] == 99
    )
    assert resp.text == "ola mundo" and (resp.input_tokens, resp.output_tokens) == (10, 10)


def test_gemini_retries_transient_then_succeeds_and_blocks_are_errors():
    from memoria_pipeline.llm import LLMRequest

    prov, calls = _gemini([LLMError("HTTP 429 do Gemini: cota"), OK])
    assert prov.complete(LLMRequest("s", "u")).text == "ola mundo" and len(calls) == 2
    for bad, msg in (
        ({"promptFeedback": {"blockReason": "SAFETY"}}, "bloqueado"),
        ({"candidates": [{"finishReason": "MAX_TOKENS"}]}, "max_tokens"),
        ({"candidates": [{"finishReason": "SAFETY"}]}, "bloqueada"),
        ({"candidates": []}, "sem candidatos"),
    ):
        prov, _ = _gemini([bad])
        with pytest.raises(LLMError, match=msg):
            prov.complete(LLMRequest("s", "u"))
    prov, calls = _gemini([LLMError("HTTP 400 do Gemini: x")])
    with pytest.raises(LLMError):
        prov.complete(LLMRequest("s", "u"))
    assert len(calls) == 1  # erro permanente não repete


def test_gemini_requires_model_and_key(monkeypatch):
    from memoria_pipeline.llm import GeminiProvider, LLMRequest, provider_from_env

    monkeypatch.delenv("MEMORIA_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(LLMError, match="MEMORIA_MODEL"):
        GeminiProvider()
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        GeminiProvider(model="m", transport=lambda *a: OK).complete(LLMRequest("s", "u"))
    with pytest.raises(LLMError, match="desconhecido"):
        provider_from_env("x")


def test_pause_duration_digits_are_not_flagged_as_numerals():
    assert not any("numerais" in i.message for i in validate_roteiro(GOOD, FATOS, RULES))


def test_only_termos_lines_are_machine_checked():
    from memoria_pipeline.validators import parse_forbidden

    md = "## Proibido\n- Dizer que a lenda é fato.\n- termos: extinta, extinto\ntermos: falida\n"
    assert parse_forbidden(md) == ("extinta", "extinto", "falida")
    assert parse_forbidden("- só prosa\n") == ()


FATOS_N = (
    FATOS
    + """
## Não confirmado
- [N01] A empresa teria mudado de nome por causa da lama nas estradas. «crianças sujavam os ônibus de barro» (fonte: tradição oral)
"""
)


def test_title_must_be_a_question_with_known_numbers_and_limits():
    from memoria_pipeline.validators import validate_titulo

    assert codes(validate_titulo("Por que a empresa repintou a frota em 1977?", FATOS_N)) == set()
    assert "titulo" in codes(validate_titulo("A empresa repintou a frota.", FATOS_N))
    assert "titulo" in codes(validate_titulo("Por que a empresa repintou a frota em 1999?", FATOS_N))
    assert "titulo" in codes(validate_titulo("", FATOS_N))
    long_title = "Por que a empresa repintou a frota inteira de vermelho e manteve o nome antigo da marca?"
    assert any(i.severity == "error" for i in validate_titulo(long_title, FATOS_N))


def test_title_cannot_state_what_is_unconfirmed():
    from memoria_pipeline.validators import validate_titulo

    got = validate_titulo("Por que a empresa nunca mudou de nome?", FATOS_N)
    assert "titulo-nao-confirmado" in codes(got)
    assert "titulo-nao-confirmado" in codes(validate_titulo("A lama mudou o nome da empresa?", FATOS_N))
    assert "titulo-nao-confirmado" not in codes(
        validate_titulo("Por que a empresa repintou a frota?", FATOS_N)
    )


def test_unconfirmed_citation_needs_hedge_in_text():
    ok = GOOD + "\nSegundo a tradição, o nome teria vindo da lama das estradas de terra. <!-- N01 -->\n"
    bad = GOOD + "\nO nome veio da lama das estradas de terra e da chuva forte. <!-- N01 -->\n"
    assert "nao-confirmado" not in codes(validate_roteiro(ok, FATOS_N, RULES))
    assert "nao-confirmado" in codes(validate_roteiro(bad, FATOS_N, RULES))
    assert "fatos" in codes(validate_roteiro(ok.replace("N01 -->", "N09 -->"), FATOS_N, RULES))


def test_agent_retries_when_title_is_unconfirmed(tmp_path):
    (tmp_path / "pesquisa").mkdir()
    (tmp_path / "pesquisa" / "fatos.md").write_text(FATOS_N, encoding="utf-8")
    c = StageContext(BY_ID["roteiro"], None, "demo", tmp_path, [])
    bad = reply(GOOD).replace("Como a empresa virou vermelha?", "Por que a empresa nunca mudou de nome?")
    provider = FakeProvider([bad, reply(GOOD)])
    RoteiroAgent(provider, RULES)(c)
    assert len(provider.requests) == 2 and "titulo-nao-confirmado" in provider.requests[1].user
    assert (tmp_path / "titulo.txt").read_text(encoding="utf-8").strip().endswith("vermelha?")


def test_negative_statements_count_as_hedges():
    from memoria_pipeline.validators import HEDGE

    for phrase in (
        "O valor não foi encontrado nos acervos.",
        "Não há registro confirmado disso.",
        "Isso não aparece nos documentos.",
    ):
        assert HEDGE.search(phrase), phrase
    assert not HEDGE.search("O nome veio da lama das estradas.")


def test_number_of_unconfirmed_item_is_valid_only_where_it_is_cited():
    """Visto com o Gemini: o validador recusava "dezoito horas" mesmo com a citação e a ressalva certas."""
    fatos = FATOS_N + "- [N09] A viagem durava 18 horas. «a viagem podia durar 18 horas ou mais» (fonte: x)\n"
    rules = RoteiroRules(min_words=1, min_cited_words=99)

    def numbers_flagged(paragraph):
        script = f"## Capítulo 1 — A\n\n{paragraph}\n"
        return [i for i in validate_roteiro(script, fatos, rules) if i.code == "numero"]

    assert numbers_flagged("Segundo a tradição, a viagem teria levado dezoito horas. <!-- N09 -->") == []
    assert numbers_flagged("A viagem levava dezoito horas.")
    assert numbers_flagged("Segundo a tradição, teria levado dezenove horas. <!-- N09 -->")
