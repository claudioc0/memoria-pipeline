"""Validadores determinísticos do roteiro: o código decide se o agente acertou, não outro modelo.

Formato do roteiro (Markdown): `## Capítulo N — título`, parágrafos de narração, `[pausa 0.8]` para pausas
dramáticas, linhas `> CENA/FOTO/FONTE/DIREÇÃO` para a edição, e `<!-- F01,F07 -->` ao fim de cada parágrafo
citando os fatos de `fatos.md` que o sustentam.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PAUSE = re.compile(r"\[pausa(?:\s+[\d.,]+)?\]")
CITATION = re.compile(r"<!--\s*([FN]\d+(?:\s*,\s*[FN]\d+)*)\s*-->")
FACT_LINE = re.compile(r"^\s*[-*]\s*\[(F\d+)\]\s*(.+)$", re.MULTILINE)
HEADING = re.compile(r"^##\s+Cap[ií]tulo\s+(\d+)\b.*$", re.MULTILINE | re.IGNORECASE)
HEDGE = re.compile(
    r"\b(teria|teriam|tradi[cç][aã]o|lenda|n[aã]o (?:\w+ )?(?:confirmad|comprovad)|segundo|dizem|vers[aã]o|"
    r"sem prova|sem documento|h[aá] quem|conta-se|diz-se|supostamente|"
    r"n[aã]o (?:\w+ ){0,2}(?:encontrad|localizad|divulgad|consta|aparece|h[aá] (?:registro|prova|documento|outra)))",
    re.IGNORECASE,
)
SENTENCE_END = (".", "?", "!", "…", ":")
CLOSERS = '"”»)'


@dataclass(frozen=True)
class Issue:
    code: str
    message: str
    severity: str = "error"  # "error" bloqueia e volta ao agente; "warning" só informa
    where: str = ""

    def line(self) -> str:
        loc = f" [{self.where}]" if self.where else ""
        return f"{self.code}{loc}: {self.message}"


@dataclass
class RoteiroRules:
    min_words: int = 900
    max_words: int = 3600
    first_minute_words: int = 160
    check_numbers: bool = True
    max_title_chars: int = 64
    min_cited_words: int = 12  # parágrafos com mais palavras que isto precisam citar fato
    reveal_terms: tuple[str, ...] = ()
    forbidden_terms: tuple[str, ...] = ()
    tts_replacements: dict[str, str] = field(
        default_factory=lambda: {"Joinville": "Joinvile", "Encol": "Encóu"}
    )


def parse_facts(fatos_md: str) -> dict[str, str]:
    return {fid: text.strip() for fid, text in FACT_LINE.findall(fatos_md)}


def parse_forbidden(proibidos_md: str) -> tuple[str, ...]:
    """Só linhas no formato `termos: extinta, extinto` são verificáveis por código; o resto é prosa para o humano."""
    terms: list[str] = []
    for raw in proibidos_md.splitlines():
        m = re.match(r"^\s*[-*]?\s*termos:\s*(.+)$", raw, re.IGNORECASE)
        if m:
            terms += [t.strip() for t in m.group(1).split(",") if t.strip()]
    return tuple(terms)


@dataclass
class Paragraph:
    chapter: int
    text: str  # narração com [pausa] preservado, sem citação
    cited: tuple[str, ...]

    @property
    def words(self) -> int:
        return len(PAUSE.sub(" ", self.text).split())


def split_body(roteiro: str) -> str:
    """Remove o front matter YAML, se houver."""
    if roteiro.startswith("---"):
        end = roteiro.find("\n---", 3)
        if end != -1:
            return roteiro[end + 4 :].lstrip("\n")
    return roteiro


def paragraphs(roteiro: str) -> list[Paragraph]:
    chapter, out = 0, []
    for raw in split_body(roteiro).splitlines():
        line = raw.strip()
        if not line or line.startswith(">"):
            continue
        heading = HEADING.match(line)
        if heading:
            chapter = int(heading.group(1))
            continue
        if line.startswith("#"):
            continue
        cited = tuple(f.strip() for m in CITATION.findall(line) for f in m.split(","))
        text = CITATION.sub("", line).strip()
        if text:
            out.append(Paragraph(chapter, text, cited))
    return out


def strip_citations(roteiro: str) -> str:
    """Versão limpa para a narração: sem citações, sem espaço sobrando ao fim da linha."""
    return "\n".join(CITATION.sub("", ln).rstrip() for ln in roteiro.splitlines()) + "\n"


def validate_roteiro(roteiro: str, fatos_md: str, rules: RoteiroRules | None = None) -> list[Issue]:
    rules = rules or RoteiroRules()
    facts = parse_facts(fatos_md)
    paras = paragraphs(roteiro)
    issues: list[Issue] = []

    if not paras:
        return [Issue("estrutura", "roteiro sem nenhum parágrafo de narração")]
    if not HEADING.search(split_body(roteiro)):
        issues.append(Issue("estrutura", "nenhum cabeçalho '## Capítulo N — título'"))

    total = sum(p.words for p in paras)
    if total < rules.min_words:
        issues.append(Issue("contagem", f"{total} palavras; mínimo {rules.min_words}"))
    if total > rules.max_words:
        issues.append(Issue("contagem", f"{total} palavras; máximo {rules.max_words}"))

    # Pausas: cada capítulo precisa de ao menos uma; termos de revelação vêm precedidos de pausa.
    chapters = sorted({p.chapter for p in paras})
    for ch in chapters:
        if not any(PAUSE.search(p.text) for p in paras if p.chapter == ch):
            issues.append(
                Issue("pausas", "capítulo sem nenhuma [pausa] antes de uma revelação", where=f"cap {ch}")
            )
    for p in paras:
        for term in rules.reveal_terms:
            for m in re.finditer(re.escape(term), p.text, re.IGNORECASE):
                before = p.text[max(0, m.start() - 60) : m.start()]
                if not PAUSE.search(before):
                    issues.append(
                        Issue(
                            "pausas", f"revelação '{term}' sem [pausa] logo antes", where=f"cap {p.chapter}"
                        )
                    )

    # Frase inteira antes da pausa: o TTS gera sílaba fantasma se a pausa cortar a frase no meio.
    for p in paras:
        for m in PAUSE.finditer(p.text):
            head = p.text[: m.start()].rstrip().rstrip(CLOSERS)
            if head and not head.endswith(SENTENCE_END):
                trecho = p.text[max(0, m.start() - 40) : m.start()].strip()
                issues.append(
                    Issue("frase-inteira", f"[pausa] corta a frase: '…{trecho}'", where=f"cap {p.chapter}")
                )

    narration = "\n".join(p.text for p in paras)
    for bad, good in rules.tts_replacements.items():
        if re.search(rf"\b{re.escape(bad)}\b", narration):
            issues.append(Issue("tts", f"escreva '{good}' em vez de '{bad}' na narração"))
    if re.search(r"S\.A\.\s+[EÉ]\b", narration):
        issues.append(
            Issue("tts", "nunca 'E'/'É' logo depois de 'S.A.': o TTS emenda na sigla; use 'S.A., porque…'")
        )
    if re.search(r"\d", PAUSE.sub(" ", narration)):  # o 0.8 de [pausa 0.8] não conta
        issues.append(Issue("tts", "numerais na narração: escreva por extenso", severity="warning"))

    for term in rules.forbidden_terms:
        if re.search(rf"\b{re.escape(term)}\b", narration, re.IGNORECASE):
            issues.append(Issue("proibido", f"termo proibido para este vídeo: '{term}'"))

    # Só fatos de fatos.md: cada citação existe, e parágrafo substancial sem citação não é aceito.
    unconfirmed = parse_unconfirmed(fatos_md)
    for p in paras:
        for fid in p.cited:
            where = f"cap {p.chapter}"
            if fid.startswith("N"):
                if fid not in unconfirmed:
                    issues.append(Issue("fatos", f"cita {fid}, que não existe em fatos.md", where=where))
                elif not HEDGE.search(p.text):
                    msg = f"{fid} é não confirmado: o parágrafo precisa dizer isso ('teria', 'segundo a tradição'…)"
                    issues.append(Issue("nao-confirmado", msg, where=where))
            elif fid not in facts:
                issues.append(Issue("fatos", f"cita {fid}, que não existe em fatos.md", where=where))
        if p.words >= rules.min_cited_words and not p.cited:
            issues.append(
                Issue("fatos", f"parágrafo sem citação de fato: '{p.text[:50]}…'", where=f"cap {p.chapter}")
            )

    # Primeiro minuto: gancho em forma de pergunta e ao menos uma pausa.
    words, kept = 0, []
    for p in paras:
        for token in p.text.split():
            kept.append(token)
            if not PAUSE.fullmatch(token) and not token.startswith("[pausa") and not token.endswith("]"):
                words += 1
            if words >= rules.first_minute_words:
                break
        if words >= rules.first_minute_words:
            break
    opening = " ".join(kept)
    if "?" not in opening:
        issues.append(
            Issue("primeiro-minuto", f"nenhuma pergunta nas primeiras {rules.first_minute_words} palavras")
        )
    if not PAUSE.search(opening):
        issues.append(
            Issue("primeiro-minuto", f"nenhuma [pausa] nas primeiras {rules.first_minute_words} palavras")
        )

    if rules.check_numbers:
        from .numeros import check_numbers  # importação tardia: numeros.py usa tipos deste módulo

        issues += check_numbers(paras, "\n".join(facts.values()))

    return issues


def blocking(issues: list[Issue]) -> list[Issue]:
    return [i for i in issues if i.severity == "error"]


# --- fatos.md -----------------------------------------------------------------------------------------------

FACT_FULL = re.compile(
    r"^\s*[-*]\s*\[(?P<id>[FN]\d+)\]\s*(?P<claim>.+?)\s*«(?P<quote>[^»]+)»\s*\(fonte:\s*(?P<source>[^)]+)\)\s*$"
)
NUMBER = re.compile(r"\d[\d.,/]*\d|\d")


def norm(text: str) -> str:
    """Minúsculas, sem pontuação, espaços colapsados: compara trechos apesar de quebras de linha do PDF."""
    return " ".join(re.sub(r"[^\w]+", " ", text.lower()).split())


def numbers(text: str) -> set[str]:
    return {re.sub(r"\D", "", m) for m in NUMBER.findall(text)}


@dataclass
class FatosRules:
    min_facts: int = 8
    min_quote_words: int = 5
    max_thesis_chars: int = 320


def sections(md: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    current = ""
    for line in md.splitlines():
        if line.startswith("## "):
            current = line[3:].strip().lower()
            out[current] = []
        elif current:
            out[current].append(line)
    return out


def validate_fatos(fatos_md: str, dossie: str, rules: FatosRules | None = None) -> list[Issue]:
    """Cada fato traz um trecho literal do dossiê entre « » e a fonte; o código confere os dois."""
    rules = rules or FatosRules()
    issues: list[Issue] = []
    dossie_norm = norm(dossie)
    seen: set[str] = set()
    n_confirmed = 0

    for raw in fatos_md.splitlines():
        if not re.match(r"^\s*[-*]\s*\[[FN]\d+\]", raw):
            continue
        m = FACT_FULL.match(raw)
        fid = re.search(r"\[([FN]\d+)\]", raw).group(1)  # type: ignore[union-attr]
        if not m:
            issues.append(
                Issue("fato-formato", "use '- [F01] afirmação «trecho literal» (fonte: …)'", where=fid)
            )
            continue
        if fid in seen:
            issues.append(Issue("fato-formato", "identificador repetido", where=fid))
        seen.add(fid)
        quote, claim = m["quote"].strip(), m["claim"]
        if len(quote.split()) < rules.min_quote_words:
            issues.append(
                Issue("fato-trecho", f"trecho com menos de {rules.min_quote_words} palavras", where=fid)
            )
        elif norm(quote) not in dossie_norm:
            issues.append(
                Issue("fato-trecho", f"trecho não aparece literalmente no dossiê: «{quote[:60]}…»", where=fid)
            )
        missing = numbers(claim) - numbers(quote)
        if missing:
            issues.append(
                Issue(
                    "fato-numero",
                    f"número(s) {sorted(missing)} da afirmação não constam no trecho citado",
                    where=fid,
                )
            )
        if not m["source"].strip():
            issues.append(Issue("fato-fonte", "fonte vazia", where=fid))
        if fid.startswith("F"):
            n_confirmed += 1

    if n_confirmed < rules.min_facts:
        issues.append(Issue("fatos", f"{n_confirmed} fatos confirmados; mínimo {rules.min_facts}"))

    secs = sections(fatos_md)
    for needed in ("linha do tempo", "divergências", "não confirmado", "tese"):
        if needed not in secs:
            issues.append(Issue("secao", f"falta a seção '## {needed.capitalize()}'"))
    for line in secs.get("não confirmado", []):
        if re.match(r"^\s*[-*]\s*\[F\d+\]", line):
            issues.append(Issue("secao", "fato não confirmado deve usar o prefixo N (ex.: [N01]), nunca F"))
    for line in secs.get("linha do tempo", []) + secs.get("divergências", []):
        if re.match(r"^\s*[-*]\s*\[N\d+\]", line):
            issues.append(Issue("secao", "fato [N..] só pode ficar na seção 'Não confirmado'"))
    thesis = " ".join(ln.strip() for ln in secs.get("tese", []) if ln.strip())
    if not thesis:
        issues.append(Issue("tese", "tese vazia"))
    elif len(thesis) > rules.max_thesis_chars or len(re.findall(r"[.!?](?:\s|$)", thesis)) > 2:
        issues.append(Issue("tese", f"a tese deve ter 1–2 frases e até {rules.max_thesis_chars} caracteres"))
    return issues


# --- título -------------------------------------------------------------------------------------------------

UNCONFIRMED_LINE = re.compile(r"^\s*[-*]\s*\[(N\d+)\]\s*(.+)$", re.MULTILINE)
ABSOLUTES = {
    "nunca", "sempre", "jamais", "unico", "unica", "primeiro", "primeira", "maior", "melhor",
    "todos", "todas", "ninguem", "tudo", "nada",
}  # fmt: skip
STOPWORDS = {
    "a", "o", "as", "os", "um", "uma", "de", "da", "do", "das", "dos", "em", "no", "na", "nos", "nas", "por",
    "para", "com", "sem", "que", "como", "e", "ou", "se", "foi", "era", "ser", "teve", "tem", "ter", "sua",
    "seu", "suas", "seus", "esse", "essa", "isso", "mais", "mas", "ao", "aos", "pelo", "pela", "entre",
    "quando", "onde", "porque", "qual", "quem", "cada", "ate", "ja", "so", "nao", "sim", "ele", "ela",
}  # fmt: skip


def parse_unconfirmed(fatos_md: str) -> dict[str, str]:
    return {fid: text.strip() for fid, text in UNCONFIRMED_LINE.findall(fatos_md)}


def _plain(word: str) -> str:
    import unicodedata

    return "".join(c for c in unicodedata.normalize("NFD", word.lower()) if unicodedata.category(c) != "Mn")


def _stems(text: str) -> set[str]:
    words = re.findall(r"[^\W\d_]+", _plain(text))
    return {w[:5] for w in words if len(w) >= 4 and w not in STOPWORDS}


def validate_titulo(title: str, fatos_md: str, rules: RoteiroRules | None = None) -> list[Issue]:
    rules = rules or RoteiroRules()
    title = title.strip()
    if not title:
        return [Issue("titulo", "o agente não devolveu <titulo>")]
    issues: list[Issue] = []
    if not title.endswith("?"):
        issues.append(Issue("titulo", "o título deve ser uma pergunta (terminar em '?')"))
    if len(title) > rules.max_title_chars + 16:
        issues.append(Issue("titulo", f"{len(title)} caracteres; máximo {rules.max_title_chars + 16}"))
    elif len(title) > rules.max_title_chars:
        issues.append(
            Issue("titulo", f"{len(title)} caracteres; o molde pede ~{rules.max_title_chars}", "warning")
        )
    for term in rules.forbidden_terms:
        if re.search(rf"\b{re.escape(term)}\b", title, re.IGNORECASE):
            issues.append(Issue("proibido", f"termo proibido no título: '{term}'"))

    # Números do título precisam constar nos fatos confirmados.
    from .numeros import fact_values, spoken_numbers

    known = fact_values("\n".join(parse_facts(fatos_md).values()))
    typed = {float(re.sub(r"\D", "", t)) for t in re.findall(r"\d[\d.]*\d|\d", title)}
    for value in typed | {s.value for s in spoken_numbers(title)}:
        if value not in known and value > 10:
            issues.append(Issue("titulo", f"o número {value:g} do título não consta nos fatos confirmados"))

    # O título não pode afirmar o que os fatos marcam como não confirmado.
    unconfirmed = parse_unconfirmed(fatos_md)
    if unconfirmed:
        every = list(parse_facts(fatos_md).values()) + list(unconfirmed.values())
        freq: dict[str, int] = {}
        for fact in every:
            for stem in _stems(fact):
                freq[stem] = freq.get(stem, 0) + 1
        heading = re.search(r"^#\s+(.+)$", fatos_md, re.MULTILINE)
        # Palavras do tema: as do título do fatos.md ("# Fatos — Tema") e, com amostra, as presentes em muitos fatos.
        topic = _stems(heading.group(1)) if heading else set()
        if len(every) >= 8:
            topic |= {s for s, n in freq.items() if n > 0.25 * len(every)}
        words = set(re.findall(r"[^\W\d_]+", _plain(title)))
        content = _stems(title) - topic
        absolute = sorted(words & ABSOLUTES)
        for fid, text in unconfirmed.items():
            shared = content & _stems(text)
            if len(shared) >= 2 or (absolute and shared):
                how = (
                    f"com o termo absoluto '{absolute[0]}'"
                    if absolute and len(shared) < 2
                    else "repetindo seus termos"
                )
                issues.append(
                    Issue(
                        "titulo-nao-confirmado",
                        f"o título trata como fato algo marcado em {fid} ({how}): «{text[:70]}…»",
                    )
                )
    return issues
