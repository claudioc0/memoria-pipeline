"""Recuperação semântica com vetorizador de mentira: nenhum modelo é baixado aqui."""

import sys

import pytest

from memoria_pipeline import embeddings as emb
from memoria_pipeline import evals
from memoria_pipeline.agents import FatosAgent, agent_registry
from memoria_pipeline.cli import main
from memoria_pipeline.llm import FakeProvider
from memoria_pipeline.rag import Chunk
from memoria_pipeline.state import Cost

CONCEITOS = (("venda", "vendeu", "vendida", "negociou"), ("frota", "ônibus", "veículos"), ("1935", "fundada"))


def fake_embed(texts):
    """Uma dimensão por conceito: sinônimos caem no mesmo eixo, coisa que o BM25 não faz."""
    return [[float(sum(w in t.lower() for w in group)) for group in CONCEITOS] for t in texts]


def chunk(n, text):
    return Chunk(f"C{n:03d}", text, n * 1000, n * 1000 + len(text))


CHUNKS = [
    chunk(1, "A empresa foi fundada em 1935."),
    chunk(2, "A família vendeu tudo ao grupo Norte."),
    chunk(3, "Eram quatro ônibus usados."),
]


def test_windows_respect_size_and_lose_no_word():
    text = "Primeira frase curta. Segunda frase aqui. " + "palavra " * 100 + "fim. Última."
    ws = emb.windows(text, 80)
    assert all(len(w) <= 80 for w in ws) and " ".join(ws).split() == text.split()
    assert emb.windows("") == []


def test_embeddings_find_synonym_that_bm25_misses():
    assert emb.BM25(CHUNKS).search("quem negociou") == []
    hits = emb.EmbeddingRetriever(CHUNKS, fake_embed).search("quem negociou", 1)
    assert hits[0].chunk.id == "C002" and hits[0].score == pytest.approx(1.0)


def test_long_chunk_is_scored_by_its_best_window():
    long = chunk(1, "Frase neutra sem assunto. " * 30 + "No fim, a frota cresceu.")
    seen = []

    def spy(texts):
        seen.extend(texts)
        return fake_embed(texts)

    hit = emb.EmbeddingRetriever([long, CHUNKS[1]], spy).search("veículos", 1)[0]
    assert hit.chunk.id == "C001" and hit.score == pytest.approx(1.0)
    assert max(map(len, seen)) <= emb.WINDOW_CHARS


def test_empty_index_and_blank_query():
    assert emb.EmbeddingRetriever([], fake_embed).search("frota") == []
    assert emb.EmbeddingRetriever(CHUNKS, fake_embed).search("  ") == []
    assert emb.HybridRetriever([], fake_embed).search("frota") == []


def test_hybrid_rewards_agreement_between_lists():
    hits = emb.HybridRetriever(CHUNKS, fake_embed).search("ônibus da frota", 3)
    assert hits[0].chunk.id == "C003" and hits[0].score == pytest.approx(2 / (emb.RRF_K + 1))
    assert emb.HybridRetriever(CHUNKS, fake_embed).search("quem negociou", 1)[0].chunk.id == "C002"


def test_factory_names_and_unknown():
    names = [emb.retriever_factory(n, fake_embed)(CHUNKS).name for n in emb.RETRIEVERS]
    assert names == list(emb.RETRIEVERS)
    with pytest.raises(ValueError, match="desconhecido"):
        emb.retriever_factory("mágico", fake_embed)


def test_missing_extra_is_reported_before_running(monkeypatch, capsys, tmp_path):
    monkeypatch.setitem(sys.modules, "fastembed", None)
    assert emb.retriever_factory("bm25") is emb.BM25
    with pytest.raises(emb.EmbeddingsUnavailable):
        emb.retriever_factory("hibrido")
    (tmp_path / "a.md").write_text("# T\n\nA frota cresceu.", encoding="utf-8")
    for argv in (
        ["search", str(tmp_path), "frota", "--retriever", "hibrido"],
        ["--runs-dir", str(tmp_path), "run", "x", "--retriever", "embeddings"],
        ["eval", "--semantic"],
    ):
        assert main(argv) == 1
        assert "[embeddings]" in capsys.readouterr().out


def test_cli_search_uses_chosen_retriever(monkeypatch, capsys, tmp_path):
    monkeypatch.setattr(emb, "local_embedder", lambda: fake_embed)
    (tmp_path / "a.md").write_text("# T\n\nA família vendeu tudo.", encoding="utf-8")
    assert main(["search", str(tmp_path), "quem negociou"]) == 0
    assert "vendeu" not in capsys.readouterr().out
    assert main(["search", str(tmp_path), "quem negociou", "--retriever", "embeddings"]) == 0
    assert "vendeu" in capsys.readouterr().out


def test_eval_reports_extra_retrievers_without_changing_the_floor():
    rep = evals.run_eval(retrievers={"embeddings": emb.retriever_factory("embeddings", fake_embed)})
    assert rep.ok and "| embeddings |" in rep.markdown()
    assert "| embeddings |" not in evals.run_eval().markdown()


def test_agent_uses_chosen_method_and_embeds_each_query_once():
    calls = []

    def spy(texts):
        calls.append(list(texts))
        return fake_embed(texts)

    dossie = "# Dossiê\n\n## Venda\n\nEm 1977 a família vendeu a empresa ao grupo Norte.\n"
    provider = FakeProvider(["<consultas>\nquem negociou a empresa\n</consultas>"])
    agent = FatosAgent(provider, retriever=emb.retriever_factory("embeddings", spy))
    _, sent, _, method = agent._retrieve(dossie, "tema", [], Cost())
    assert method == "embeddings" and any("vendeu" in c.text for c in sent)
    assert calls.count(["quem negociou a empresa"]) == 1


def test_registry_passes_retriever_to_fatos_agent():
    factory = emb.retriever_factory("hibrido", fake_embed)
    assert agent_registry(FakeProvider(["ok"]), retriever=factory)["fatos"].make_retriever is factory
    assert agent_registry(FakeProvider(["ok"]))["fatos"].make_retriever is emb.BM25
