import json

from memoria_pipeline import evals
from memoria_pipeline.adapters import StageContext
from memoria_pipeline.agents import FatosAgent
from memoria_pipeline.agents.fatos import parse_queries
from memoria_pipeline.cli import main
from memoria_pipeline.llm import FakeProvider
from memoria_pipeline.rag import BM25, chunk_of, chunk_text, locate, stem, tokenize
from memoria_pipeline.stages import BY_ID
from memoria_pipeline.validators import FatosRules

TEXT = """# Dossiê

## Fundação

A empresa foi fundada em 1935 por dois irmãos. Começou com quatro ônibus usados na rota de Aparecida.

## Venda

Em setembro de 1977 os herdeiros venderam a empresa ao grupo Norte. O valor não foi divulgado.
"""


def test_chunks_keep_offsets_headings_and_do_not_cross_sections():
    cs = chunk_text(TEXT, target=120, overlap=30)
    assert all(TEXT[c.start : c.end] == c.text for c in cs)
    assert {c.heading for c in cs} == {"Fundação", "Venda"}
    assert all(
        ("1977" in c.text) == (c.heading == "Venda") for c in cs if "1977" in c.text or "1935" in c.text
    )
    assert [c.id for c in cs] == [f"C{n:03d}" for n in range(1, len(cs) + 1)]


def test_tokenizer_strips_accents_stopwords_and_stems_but_keeps_numbers():
    assert tokenize("A Venda foi em 1977, pelos Herdeiros!") == [stem("venda"), "1977", stem("herdeiros")]
    assert stem("ônibus") == "onibu" or stem("onibus") in (
        "onibu",
        "onibus",
    )  # radical leve, sem garantia fina
    assert tokenize("vendida")[0] == tokenize("venda")[0]


def test_bm25_ranks_by_relevance_and_ignores_unknown_terms():
    cs = chunk_text(TEXT, target=120, overlap=30)
    top = BM25(cs).search("quando os herdeiros venderam a empresa em 1977", 3)
    assert top and "1977" in top[0].chunk.text and top[0].score >= top[-1].score
    assert BM25(cs).search("zzz qqq", 3) == []
    assert BM25([]).search("qualquer", 3) == []


def test_locate_tolerates_case_punctuation_and_line_breaks():
    raw = "Em setembro de\n1977, os Herdeiros venderam."
    pos = locate(raw, "setembro de 1977 os herdeiros venderam")
    assert pos and raw[pos[0] : pos[1]].startswith("setembro") and raw[pos[0] : pos[1]].endswith("venderam")
    assert locate(raw, "frase que não existe") is None
    cs = chunk_text(TEXT, 120, 30)
    p = locate(TEXT, "fundada em 1935")
    assert chunk_of(cs, p[0]).heading == "Fundação"


def test_parse_queries_variants():
    got = parse_queries(
        "<consultas>\n- venda da empresa 1977\n2. lenda do nome\n1\n- venda da empresa 1977\n</consultas>"
    )
    assert got == ["venda da empresa 1977", "lenda do nome"]


def test_synthetic_eval_bm25_beats_no_retrieval_and_meets_floor():
    r = evals.rag_eval()
    assert r["perguntas"] == 60 and r["bm25"]["recall@5"] >= evals.RAG_MIN_RECALL_AT_5
    assert r["bm25"]["recall@3"] > r["sem_recuperacao"]["recall@3"] + 0.5
    assert evals.rag_eval(8, 3) != r  # semente e tamanho mudam o conjunto


def test_eval_fails_when_retrieval_regresses(monkeypatch):
    class Broken:
        def __init__(self, chunks):
            self.chunks = chunks

        def search(self, query, k=5):
            return []

    monkeypatch.setattr(evals, "BM25", Broken)
    assert not evals.run_eval().rag_ok


# --- agente de fatos em modo RAG -------------------------------------------------------------------------

FATOS = """<fatos>
# Fatos — Viação Exemplo

## Linha do tempo
- [F01] Fundada em 1935 por dois irmãos. «fundada em 1935 por dois irmãos, com quatro ônibus usados» (fonte: dossiê)
- [F02] Venda em setembro de 1977. «Em setembro de 1977 os herdeiros venderam a empresa» (fonte: dossiê)
- [F03] Repintura em 1978. «repintou a frota de vermelho em 1978» (fonte: dossiê)

## Divergências
- [F04] Valor não divulgado. «O valor não foi divulgado» (fonte: dossiê)

## Não confirmado
- [N01] Origem do nome. «o nome teria vindo da lama das estradas de terra» (fonte: tradição oral)

## Tese
A marca sobreviveu porque o nome ficou.
</fatos>"""


def video(tmp_path, dossie=evals.DOSSIE):
    (tmp_path / "pesquisa").mkdir()
    (tmp_path / "pesquisa" / "dossie.md").write_text(dossie, encoding="utf-8")
    return StageContext(BY_ID["fatos"], None, "demo", tmp_path, [])


def test_rag_mode_sends_only_retrieved_chunks_and_traces_each_fact(tmp_path):
    big = evals.DOSSIE + "\n\n" + evals.rag_corpus(6)[0]
    prov = FakeProvider(
        ["<consultas>\nfundação irmãos 1935\nvenda herdeiros 1977\nlenda nome lama\n</consultas>", FATOS]
    )
    res = FatosAgent(prov, FatosRules(min_facts=3), rag="on", context_chars=900)(video(tmp_path, big))
    assert "rag-bm25" in res.note and len(prov.requests) == 2
    ask = prov.requests[1].user
    assert (
        "Trechos recuperados" in ask
        and "1977" in ask
        and "Viação Cantagalo" not in ask.split("Trechos recuperados")[0]
    )
    assert len(ask) < len(big) + 1500
    rep = json.loads((tmp_path / "pesquisa" / "fatos.validacao.json").read_text(encoding="utf-8"))
    assert rep["rag"]["trechos_enviados"] < rep["rag"]["trechos_total"] and rep["rag"]["consultas"]
    src = json.loads((tmp_path / "pesquisa" / "fatos.fontes.json").read_text(encoding="utf-8"))
    assert [s["fato"] for s in src] == ["F01", "F02", "F03", "F04", "N01"]
    assert all(s["trecho"] and s["recuperado"] for s in src)


def test_auto_mode_uses_whole_dossier_when_short_and_rag_when_long(tmp_path):
    prov = FakeProvider([FATOS])
    res = FatosAgent(prov, FatosRules(min_facts=3))(
        video(tmp_path)
    )  # dossiê curto: sem planejamento de consultas
    assert "dossiê inteiro" in res.note and len(prov.requests) == 1
    assert "# dossie.md" in prov.requests[0].user
    other = tmp_path / "b"
    other.mkdir()
    prov2 = FakeProvider(["<consultas>venda herdeiros 1977</consultas>", FATOS])
    agent = FatosAgent(prov2, FatosRules(min_facts=3), rag="auto", rag_min_chars=100)
    assert "rag-bm25" in agent(video(other)).note and len(prov2.requests) == 2


def test_search_cli_over_a_folder(tmp_path, capsys):
    (tmp_path / "a.md").write_text(TEXT, encoding="utf-8")
    (tmp_path / "b.md").write_text(
        "# Outro\n\nA empresa Beta faliu em 1999 depois de uma greve.", encoding="utf-8"
    )
    assert main(["search", str(tmp_path), "greve da empresa Beta", "-k", "1"]) == 0
    assert "b.md" in capsys.readouterr().out
    assert main(["search", str(tmp_path / "vazio"), "x"]) == 1
