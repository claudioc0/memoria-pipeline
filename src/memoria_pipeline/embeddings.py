"""Recuperação semântica local e híbrida, atrás da mesma interface `Retriever` do BM25.

O modelo é aberto e roda na CPU (extra opcional `[embeddings]`): sem chave, sem custo por chamada e sem enviar o
dossiê a terceiros. Só o download do modelo, na primeira vez, usa a rede. As funções de busca recebem o vetorizador
por parâmetro, então os testes não baixam nada.

O modelo padrão lê 128 tokens por entrada, menos que um trecho do dossiê. Por isso cada trecho vira janelas curtas e
vale a melhor: sem isso o fim do trecho seria ignorado em silêncio.
"""

from __future__ import annotations

import importlib.util
import math
import os
from collections.abc import Callable, Sequence
from functools import lru_cache

from .rag import BM25, SENTENCE_END, Chunk, Hit, Retriever

Embedder = Callable[[list[str]], Sequence[Sequence[float]]]
RetrieverFactory = Callable[[list[Chunk]], Retriever]

DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
WINDOW_CHARS = 300  # ~75 a 100 tokens em português, com folga para o título da seção
RETRIEVERS = ("bm25", "embeddings", "hibrido")
RRF_K = 60  # constante usual da fusão por posição (reciprocal rank fusion)


class EmbeddingsUnavailable(RuntimeError):
    pass


def windows(text: str, size: int = WINDOW_CHARS) -> list[str]:
    """Frases agrupadas até `size` caracteres; frase maior que isso é partida em palavras."""
    out: list[str] = []
    current = ""
    for sentence in SENTENCE_END.split(" ".join(text.split())):
        for piece in _split_long(sentence, size):
            if current and len(current) + 1 + len(piece) > size:
                out.append(current)
                current = piece
            else:
                current = f"{current} {piece}".strip()
    return [*out, current] if current else out


def _split_long(sentence: str, size: int) -> list[str]:
    if len(sentence) <= size:
        return [sentence]
    pieces, current = [], ""
    for word in sentence.split():
        if current and len(current) + 1 + len(word) > size:
            pieces.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    return [*pieces, current]


def _unit(vector: Sequence[float]) -> list[float]:
    values = [float(v) for v in vector]
    norm = math.sqrt(sum(v * v for v in values))
    return [v / norm for v in values] if norm else values


class EmbeddingRetriever:
    """Similaridade de cosseno entre a consulta e a melhor janela de cada trecho."""

    name = "embeddings"

    def __init__(self, chunks: list[Chunk], embed: Embedder):
        self.chunks, self._embed = chunks, embed
        texts, self._owner = [], []
        for n, chunk in enumerate(chunks):
            for window in windows(chunk.text):
                texts.append(f"{chunk.heading}: {window}" if chunk.heading else window)
                self._owner.append(n)
        self._vectors = [_unit(v) for v in embed(texts)] if texts else []

    def search(self, query: str, k: int = 5) -> list[Hit]:
        if not self._vectors or not query.strip():
            return []
        q = _unit(self._embed([query])[0])
        best: dict[int, float] = {}
        for owner, vector in zip(self._owner, self._vectors, strict=True):
            score = sum(a * b for a, b in zip(q, vector, strict=True))
            best[owner] = max(score, best.get(owner, -1.0))
        hits = [Hit(self.chunks[n], score) for n, score in best.items()]
        hits.sort(key=lambda h: (-h.score, h.chunk.start))
        return hits[:k]


class HybridRetriever:
    """Funde BM25 e embeddings pela posição em cada lista (RRF): não compara pontuações de escalas diferentes."""

    name = "hibrido"

    def __init__(self, chunks: list[Chunk], embed: Embedder):
        self._parts: list[Retriever] = [BM25(chunks), EmbeddingRetriever(chunks, embed)]

    def search(self, query: str, k: int = 5) -> list[Hit]:
        depth = max(20, k * 4)
        scores: dict[str, float] = {}
        by_id: dict[str, Chunk] = {}
        for part in self._parts:
            for rank, hit in enumerate(part.search(query, depth), 1):
                by_id[hit.chunk.id] = hit.chunk
                scores[hit.chunk.id] = scores.get(hit.chunk.id, 0.0) + 1 / (RRF_K + rank)
        hits = [Hit(by_id[i], s) for i, s in scores.items()]
        hits.sort(key=lambda h: (-h.score, h.chunk.start))
        return hits[:k]


@lru_cache(maxsize=2)
def _engine(model: str):
    from fastembed import TextEmbedding

    return TextEmbedding(model)


def local_embedder(model: str | None = None) -> Embedder:
    """Modelo local via fastembed (ONNX, CPU). `MEMORIA_EMBED_MODEL` troca o modelo.

    A falta do extra aparece já aqui; o modelo só carrega na primeira busca e fica em memória.
    """
    if importlib.util.find_spec("fastembed") is None:
        raise EmbeddingsUnavailable(
            "recuperação semântica pede o extra: pip install 'memoria-pipeline[embeddings]'"
        )
    name = model or os.environ.get("MEMORIA_EMBED_MODEL") or DEFAULT_MODEL
    return lambda texts: [v.tolist() for v in _engine(name).embed(texts)]


def retriever_factory(name: str, embed: Embedder | None = None) -> RetrieverFactory:
    """`bm25`, `embeddings` ou `hibrido`."""
    if name == "bm25":
        return BM25
    kinds = {"embeddings": EmbeddingRetriever, "hibrido": HybridRetriever}
    if name not in kinds:
        raise ValueError(f"recuperador desconhecido: {name!r} (use {', '.join(RETRIEVERS)})")
    embedder = embed or local_embedder()
    return lambda chunks: kinds[name](chunks, embedder)
