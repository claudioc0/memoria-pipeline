"""Recuperação (RAG) sem dependências: divisão em trechos, BM25 e localização de citações.

`Retriever` é uma interface de uma função: BM25 é a implementação de base, determinística e sem custo; os
recuperadores semântico e híbrido (`embeddings.py`) entram atrás da mesma interface e usam as mesmas métricas.
Cada trecho guarda os deslocamentos no texto original, o que permite apontar de qual trecho veio uma citação.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Protocol

HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*\S)\s*$")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZÀ-Ý0-9«\"(\[])")

STOPWORDS = frozenset(
    [
        "a",
        "o",
        "as",
        "os",
        "um",
        "uma",
        "uns",
        "umas",
        "de",
        "do",
        "da",
        "dos",
        "das",
        "em",
        "no",
        "na",
        "nos",
        "nas",
        "por",
        "para",
        "com",
        "sem",
        "sob",
        "sobre",
        "entre",
        "e",
        "ou",
        "mas",
        "que",
        "se",
        "ao",
        "aos",
        "à",
        "às",
        "pelo",
        "pela",
        "pelos",
        "pelas",
        "seu",
        "sua",
        "seus",
        "suas",
        "ele",
        "ela",
        "eles",
        "elas",
        "foi",
        "era",
        "são",
        "ser",
        "teve",
        "tem",
        "há",
        "já",
        "mais",
        "menos",
        "muito",
        "muita",
        "também",
        "como",
        "quando",
        "onde",
        "qual",
        "quais",
        "quem",
        "isso",
        "isto",
        "esse",
        "essa",
        "este",
        "esta",
    ]
)


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def stem(word: str) -> str:
    """Radical leve (plural e sufixos comuns do português): suficiente para casar 'vendida' com 'venda'."""
    for suffix in (
        "coes",
        "cao",
        "mente",
        "idade",
        "adas",
        "idas",
        "ados",
        "idos",
        "ada",
        "ida",
        "ado",
        "ido",
    ):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    if len(word) > 4 and word.endswith("es"):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s"):
        word = word[:-1]
    if len(word) >= 5 and word[-1] in "aoe":  # venda/vendo/vende → vend
        word = word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    """Minúsculas, sem acento, sem palavras vazias; números (anos, valores) ficam como estão."""
    words = re.findall(r"\w+", strip_accents(text.lower()))
    stop = {strip_accents(s) for s in STOPWORDS}
    return [w if w.isdigit() else stem(w) for w in words if w not in stop]


@dataclass(frozen=True)
class Chunk:
    id: str  # C001, C002, ...
    text: str
    start: int  # deslocamento no texto original (inclusive)
    end: int  # (exclusive)
    heading: str = ""

    @property
    def search_text(self) -> str:
        return f"{self.heading}\n{self.text}" if self.heading else self.text


def chunk_text(text: str, target: int = 700, overlap: int = 150) -> list[Chunk]:
    """Janelas de frases de ~`target` caracteres, com `overlap`, sem atravessar títulos markdown.

    Os deslocamentos apontam para `text` original, então `text[c.start:c.end] == c.text`.
    """
    spans: list[tuple[int, int, str]] = []  # (início, fim, título vigente) de cada frase
    heading = ""
    for block in re.finditer(r"[^\n]+(?:\n(?!\s*\n)[^\n]+)*", text):  # parágrafos
        raw = block.group(0)
        first = raw.split("\n", 1)[0]
        if m := HEADING.match(first):
            heading = m.group(1)
            if "\n" not in raw:
                continue
            skip = len(first) + 1
            raw, base = raw[skip:], block.start() + skip
        else:
            base = block.start()
        cursor = 0
        for piece in SENTENCE_END.split(raw):
            idx = raw.index(piece, cursor)
            cursor = idx + len(piece)
            if piece.strip():
                spans.append((base + idx, base + cursor, heading))
    chunks: list[Chunk] = []
    i = 0
    while i < len(spans):
        j, head = i, spans[i][2]
        while j < len(spans) and spans[j][2] == head and (j == i or spans[j][1] - spans[i][0] <= target):
            j += 1
        start, end = spans[i][0], spans[j - 1][1]
        chunks.append(Chunk(f"C{len(chunks) + 1:03d}", text[start:end], start, end, head))
        if j >= len(spans) or spans[j][2] != head:
            i = j
            continue
        k = j  # recua frases para formar a sobreposição
        while k - 1 > i and spans[j - 1][1] - spans[k - 1][0] <= overlap:
            k -= 1
        i = max(k, i + 1)
    return chunks


@dataclass(frozen=True)
class Hit:
    chunk: Chunk
    score: float


class Retriever(Protocol):
    def search(self, query: str, k: int = 5) -> list[Hit]: ...


class BM25:
    """BM25 Okapi (k1=1,5, b=0,75) sobre os trechos; título da seção entra no texto indexado."""

    name = "bm25"

    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75):
        self.chunks, self.k1, self.b = chunks, k1, b
        self._tf = [Counter(tokenize(c.search_text)) for c in chunks]
        self._len = [sum(tf.values()) for tf in self._tf]
        self._avg = (sum(self._len) / len(chunks)) if chunks else 0.0
        df: Counter[str] = Counter()
        for tf in self._tf:
            df.update(tf.keys())
        n = len(chunks)
        self._idf = {t: math.log(1 + (n - d + 0.5) / (d + 0.5)) for t, d in df.items()}

    def search(self, query: str, k: int = 5) -> list[Hit]:
        terms = [t for t in dict.fromkeys(tokenize(query)) if t in self._idf]
        scored = []
        for n, tf in enumerate(self._tf):
            score = 0.0
            for t in terms:
                f = tf.get(t, 0)
                if f:
                    norm = 1 - self.b + self.b * self._len[n] / self._avg
                    score += self._idf[t] * f * (self.k1 + 1) / (f + self.k1 * norm)
            if score > 0:
                scored.append(Hit(self.chunks[n], score))
        scored.sort(key=lambda h: (-h.score, h.chunk.start))
        return scored[:k]


def locate(text: str, quote: str) -> tuple[int, int] | None:
    """Posição de `quote` em `text` ignorando maiúsculas, pontuação e quebras de linha (como o validador)."""
    chars: list[str] = []
    origin: list[int] = []
    prev_space = True
    for i, ch in enumerate(text):
        if re.match(r"\w", ch):
            chars.append(ch.lower())
            origin.append(i)
            prev_space = False
        elif not prev_space:
            chars.append(" ")
            origin.append(i)
            prev_space = True
    flat = "".join(chars)
    needle = " ".join(re.sub(r"[^\w]+", " ", quote.lower()).split())
    at = flat.find(needle) if needle else -1
    if at < 0:
        return None
    return origin[at], origin[at + len(needle) - 1] + 1


def chunk_of(chunks: list[Chunk], offset: int) -> Chunk | None:
    return next((c for c in chunks if c.start <= offset < c.end), None)
