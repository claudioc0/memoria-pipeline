"""Números por extenso (pt-BR) -> valores, para conferir a narração contra os fatos.

A narração do canal escreve tudo por extenso ("mil novecentos e setenta e sete"), então comparar dígitos não
serve. Aqui o texto é convertido em valores e cada valor precisa (a) constar nos fatos, (b) ser a diferença
entre dois números dos fatos (aviso: "três anos depois"), ou (c) ser uma contagem pequena de narrativa.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .validators import PAUSE, Issue, Paragraph

UNITS = {
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "três": 3, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6,
    "sete": 7, "oito": 8, "nove": 9,
}  # fmt: skip
TEENS = {
    "dez": 10, "onze": 11, "doze": 12, "treze": 13, "catorze": 14, "quatorze": 14, "quinze": 15,
    "dezesseis": 16, "dezeseis": 16, "dezessete": 17, "dezoito": 18, "dezenove": 19,
}  # fmt: skip
TENS = {
    "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50, "sessenta": 60, "setenta": 70,
    "oitenta": 80, "noventa": 90,
}  # fmt: skip
HUNDREDS = {
    "cem": 100, "cento": 100, "duzentos": 200, "duzentas": 200, "trezentos": 300, "trezentas": 300,
    "quatrocentos": 400, "quatrocentas": 400, "quinhentos": 500, "quinhentas": 500, "seiscentos": 600,
    "seiscentas": 600, "setecentos": 700, "setecentas": 700, "oitocentos": 800, "oitocentas": 800,
    "novecentos": 900, "novecentas": 900,
}  # fmt: skip
BIG = {"milhão": 10**6, "milhões": 10**6, "milhao": 10**6, "bilhão": 10**9, "bilhões": 10**9}
DURATIONS = {
    "ano", "anos", "mês", "meses", "dia", "dias", "década", "décadas", "século", "séculos", "semana", "semanas",
}  # fmt: skip
TOKEN = re.compile(r"\d[\d.,]*\d|\d|[^\W\d_]+|[^\w\s]", re.UNICODE)


def _kind(word: str) -> tuple[str, int] | None:
    if word in UNITS:
        return "u", UNITS[word]
    if word in TEENS:
        return "t", TEENS[word]
    if word in TENS:
        return "d", TENS[word]
    if word in HUNDREDS:
        return "h", HUNDREDS[word]
    if word == "mil":
        return "s", 1000
    if word in BIG:
        return "S", BIG[word]
    return None


_DIRECT = {"s": "hdtu", "S": "hdtus", "h": "sS", "d": "sS", "t": "sS", "u": "sS"}  # depois do tipo X sem "e"
_AFTER_E = {"h": "dtu", "d": "u", "s": "hdtu", "S": "hdtus"}  # depois do tipo X com "e"


def _read(tokens: list[str], i: int, scales: bool = True) -> tuple[float, int] | None:
    """Lê um número por extenso a partir de tokens[i]; devolve (valor, índice seguinte)."""
    total = partial = cur = 0
    last: str | None = None
    joined = False  # um 'e' válido acabou de autorizar a próxima palavra
    j, n = i, len(tokens)
    while j < n:
        w = tokens[j]
        if w == "e":
            nxt = _kind(tokens[j + 1]) if j + 1 < n else None
            if last and nxt and nxt[0] in _AFTER_E.get(last, ""):
                j += 1
                joined = True
                continue
            break
        k = _kind(w)
        if k is None:
            break
        kind, v = k
        if kind in "sS" and not scales:
            break
        if last is not None and not joined and kind not in _DIRECT[last]:
            break
        joined = False
        if kind == "s":
            partial += (cur or 1) * 1000
            cur = 0
        elif kind == "S":
            total += (partial + cur or 1) * v
            partial = cur = 0
        else:
            cur += v
        last = kind
        j += 1
    if last is None:
        return None
    return float(total + partial + cur), j


@dataclass(frozen=True)
class Spoken:
    value: float
    text: str
    next_word: str


def spoken_numbers(text: str) -> list[Spoken]:
    tokens = [t.lower() for t in TOKEN.findall(text)]
    out, i = [], 0
    while i < len(tokens):
        if not _kind(tokens[i]) or (tokens[i] == "cento" and i and tokens[i - 1] == "por"):  # 'por cento'
            i += 1
            continue
        got = _read(tokens, i)
        if not got:
            i += 1
            continue
        value, j = got
        if j < len(tokens) and tokens[j] == "vírgula":
            frac = _read(tokens, j + 1, scales=False)
            if frac:
                digits = len(str(int(frac[0])))
                value += frac[0] / 10**digits
                j = frac[1]
                if j < len(tokens) and tokens[j] in BIG:
                    value *= BIG[tokens[j]]
                    j += 1
                elif j < len(tokens) and tokens[j] == "mil":
                    value *= 1000
                    j += 1
        out.append(Spoken(round(value, 6), " ".join(tokens[i:j]), tokens[j] if j < len(tokens) else ""))
        i = j
    return out


def _digits_value(tok: str) -> float:
    if re.fullmatch(r"\d{1,3}(\.\d{3})+(,\d+)?", tok):
        return float(tok.replace(".", "").replace(",", "."))
    if "," in tok and "." in tok:
        return float(tok.replace(".", "").replace(",", "."))
    return float(tok.replace(",", "."))


def fact_values(text: str) -> set[float]:
    """Todos os números dos fatos (dígitos e por extenso), com a versão escalada de 'N milhões'."""
    tokens = [t.lower() for t in TOKEN.findall(text)]
    values: set[float] = {s.value for s in spoken_numbers(text)}
    for i, tok in enumerate(tokens):
        if re.fullmatch(r"\d[\d.,]*\d|\d", tok):
            try:
                v = _digits_value(tok)
            except ValueError:
                continue
            values.add(round(v, 6))
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if nxt in BIG:
                values.add(round(v * BIG[nxt], 6))
            elif nxt == "mil":
                values.add(round(v * 1000, 6))
    return values


def _derivation(v: float, pool: list[float]) -> tuple[float, float] | None:
    """Par de valores dos fatos cuja diferença é v; diferenças pequenas preferem pares de anos."""
    best: tuple[float, float] | None = None
    for a in pool:
        for b in pool:
            if a > b and abs((a - b) - v) < 1e-6:
                if v < 200 and 1000 <= b and a <= 2100:
                    return a, b
                best = best or (a, b)
    return best


def check_numbers(paras: list[Paragraph], facts_text: str, small_count_max: int = 10) -> list[Issue]:
    known = fact_values(facts_text)
    pool = sorted(v for v in known if v < 10**7)
    issues: list[Issue] = []
    for p in paras:
        where = f"cap {p.chapter}"
        for sp in spoken_numbers(PAUSE.sub(" ", p.text)):
            v = sp.value
            if v in known or (v < 100 and (1900 + v in known or 2000 + v in known)):
                continue
            if v <= small_count_max and sp.next_word not in DURATIONS:
                continue  # contagem de narrativa ("quatro famílias", "duas versões")
            near = next((k for k in sorted(known) if k >= 1000 and abs(v - k) <= 0.01 * k), None)
            pair = _derivation(v, pool)
            if near is not None:
                msg = f"'{sp.text}' ({v:g}) é arredondamento de {near:g} nos fatos"
                issues.append(Issue("numero-arredondado", msg, severity="warning", where=where))
            elif pair:
                msg = (
                    f"'{sp.text}' ({v:g}) não consta nos fatos; é {pair[0]:g} − {pair[1]:g}: confira a conta"
                )
                issues.append(Issue("numero-derivado", msg, severity="warning", where=where))
            else:
                msg = f"'{sp.text}' ({v:g}) não consta nos fatos nem é diferença entre dois deles"
                issues.append(Issue("numero", msg, where=where))
    return issues
