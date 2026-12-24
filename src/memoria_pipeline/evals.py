"""Avaliação de regressão dos validadores por mutação: sem API, sem custo, determinística.

Parte de um conjunto limpo (dossiê, fatos, roteiro, título, cenas) que passa em todos os validadores e injeta
uma falha por vez, do tipo que um modelo de verdade comete. O resultado é a taxa de falhas detectadas, com o
código esperado, e a taxa de falso alarme no conjunto limpo. Se um validador for afrouxado, a taxa cai.
O conteúdo é inventado ("Viação Exemplo"): nada vem de dados do canal.
"""

from __future__ import annotations

import copy
import json
import random
from collections.abc import Callable
from dataclasses import dataclass, field

from .agents.imagens_prompts import validate_prompts
from .embeddings import RetrieverFactory
from .rag import BM25, Chunk, Retriever, chunk_text
from .scenes import Asset, Timing, Word, parse_spec, validate_scenes
from .validators import (
    FatosRules,
    Issue,
    RoteiroRules,
    validate_fatos,
    validate_roteiro,
    validate_titulo,
)

DOSSIE = """A Viação Exemplo foi fundada em 1935 por dois irmãos, com quatro ônibus usados na rota até Aparecida.
Em setembro de 1977 os herdeiros venderam a empresa ao grupo Norte. O valor não foi divulgado.
O novo dono repintou a frota de vermelho em 1978 e manteve o nome antigo.
Segundo a tradição oral, o nome teria vindo da lama das estradas de terra. Não há registro escrito dessa versão."""

FATOS = """# Fatos — Viação Exemplo

## Linha do tempo
- [F01] A empresa foi fundada em 1935 com quatro ônibus usados. «fundada em 1935 por dois irmãos, com quatro ônibus usados» (fonte: dossiê)
- [F02] Os herdeiros venderam a empresa em setembro de 1977. «Em setembro de 1977 os herdeiros venderam a empresa» (fonte: dossiê)
- [F03] O novo dono repintou a frota de vermelho em 1978. «repintou a frota de vermelho em 1978» (fonte: dossiê)

## Divergências
- [F04] O valor da venda não foi divulgado. «O valor não foi divulgado» (fonte: dossiê)

## Não confirmado
- [N01] Que o nome veio da lama das estradas de terra. «o nome teria vindo da lama das estradas de terra» (fonte: tradição oral)

## Tese
A marca sobreviveu à venda porque o nome ficou.
"""

ROTEIRO = """## Capítulo 1 — A fundação

Mil novecentos e trinta e cinco. Dois irmãos e quatro ônibus usados. [pausa 0.8] Por que a empresa mudou de cor? <!-- F01 -->

## Capítulo 2 — A virada

Em setembro de mil novecentos e setenta e sete, os herdeiros venderam a empresa. [pausa 1.0] O valor da venda não foi divulgado. <!-- F02 --> <!-- F04 -->

O novo dono repintou a frota de vermelho em mil novecentos e setenta e oito. <!-- F03 -->

Segundo a tradição, o nome teria vindo da lama das estradas de terra. <!-- N01 -->
"""

TITULO = "Por que a Viação Exemplo repintou a frota?"
ROTEIRO_RULES = RoteiroRules(min_words=20, max_words=400, min_cited_words=5)

NARRACAO = (
    "Em mil novecentos e setenta e sete a empresa foi vendida. "
    "O novo dono repintou a frota de vermelho. Mas manteve o nome antigo. "
    "Quatro ônibus usados faziam a rota até Aparecida. A estrada era de terra. "
    "Anos depois a empresa cresceu muito."
)
CENAS_FATOS = (
    "# Fatos — Demo\n- [F01] Em 1977 a empresa foi vendida. «Em 1977 a empresa foi vendida» (fonte: x)\n"
    "- [F02] O dono repintou a frota.\n"
)
ASSETS = {
    "foto-onibus": Asset("foto-onibus", "photo", "onibus.jpg", "Fulano, CC BY 2.0"),
    "ia-garagem": Asset("ia-garagem", "illustration", "garagem.png"),
    "fig-chave": Asset("fig-chave", "sticker", "chave.png"),
}


def cenas() -> dict:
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


def timing(dt: float = 0.5) -> Timing:
    words = NARRACAO.split()
    return Timing(
        duracao=len(words) * dt,
        palavras=[Word(palavra=w, inicio=i * dt, fim=(i + 1) * dt) for i, w in enumerate(words)],
    )


def _imagem_bloco(ch: int) -> str:
    return (
        f"## Capítulo {ch:02d}\n"
        f"### ia-c{ch}-a · illustration · 16:9\nGaragem antiga ao entardecer, ilustração editorial, sem texto.\n"
        f"### ia-c{ch}-b · illustration · 16:9\nEstrada de terra ao amanhecer, ilustração editorial, sem texto.\n"
        f"### fig-c{ch}-a · sticker · 1:1\nUma chave antiga sobre fundo verde chapado, sem texto.\n"
        f"### fig-c{ch}-b · sticker · 1:1\nUm ônibus de brinquedo sobre fundo verde chapado, sem texto.\n"
    )


IMAGENS = _imagem_bloco(1) + _imagem_bloco(2)


@dataclass
class Case:
    """Entradas de um validador. Cada mutação devolve uma cópia alterada."""

    dossie: str = DOSSIE
    fatos: str = FATOS
    roteiro: str = ROTEIRO
    titulo: str = TITULO
    cenas: dict = field(default_factory=cenas)
    assets: dict = field(default_factory=lambda: dict(ASSETS))
    imagens: str = IMAGENS


def run_validators(c: Case) -> list[tuple[str, Issue]]:
    """Todos os validadores sobre o caso; devolve só os erros bloqueantes, marcados com o estágio."""
    found: list[tuple[str, Issue]] = []

    def add(stage: str, issues: list[Issue]) -> None:
        found.extend((stage, i) for i in issues if i.severity == "error")

    add("fatos", validate_fatos(c.fatos, c.dossie, FatosRules(min_facts=3)))
    add("roteiro", validate_roteiro(c.roteiro, c.fatos, ROTEIRO_RULES))
    add("titulo", validate_titulo(c.titulo, c.fatos, ROTEIRO_RULES))
    add("imagens_prompts", validate_prompts(c.imagens, {1, 2}))
    try:
        spec = parse_spec(json.dumps(c.cenas))
    except ValueError as exc:
        found.append(("cenas", Issue("schema", str(exc))))
    else:
        add("cenas", validate_scenes(spec, timing(), CENAS_FATOS, c.assets)[1])
    return found


@dataclass(frozen=True)
class Mutation:
    id: str
    stage: str  # estágio cujo validador deve pegar a falha
    expect: str  # código de problema esperado
    why: str  # o erro real de modelo que isto imita
    apply: Callable[[Case], None]


def _rep(field_name: str, old: str, new: str) -> Callable[[Case], None]:
    def go(c: Case) -> None:
        text = getattr(c, field_name)
        if old not in text:
            raise AssertionError(f"mutação inválida: {old!r} não está em {field_name}")
        setattr(c, field_name, text.replace(old, new, 1))

    return go


def _scene(idx: int, **changes) -> Callable[[Case], None]:
    def go(c: Case) -> None:
        c.cenas["scenes"][idx].update(changes)

    return go


MUTATIONS: tuple[Mutation, ...] = (
    Mutation("fato-citacao-inventada", "fatos", "fato-trecho", "trecho que não existe no dossiê",
             _rep("fatos", "«repintou a frota de vermelho em 1978»", "«pintou a frota de azul em 1978»")),
    Mutation("fato-numero-fora-do-trecho", "fatos", "fato-numero", "número na afirmação que o trecho não contém",
             _rep("fatos", "a empresa em setembro de 1977.", "a empresa em setembro de 1987.")),
    Mutation("roteiro-fato-inexistente", "roteiro", "fatos", "cita [F99] que não existe",
             _rep("roteiro", "<!-- F03 -->", "<!-- F99 -->")),
    Mutation("roteiro-sem-citacao", "roteiro", "fatos", "parágrafo factual sem citação",
             _rep("roteiro", " <!-- F03 -->", "")),
    Mutation("roteiro-ano-trocado", "roteiro", "numero", "ano falado diferente do fato",
             _rep("roteiro", "setenta e oito", "setenta e nove")),
    Mutation("roteiro-pausa-no-meio", "roteiro", "frase-inteira", "[pausa] cortando a frase",
             _rep("roteiro", "quatro ônibus usados. [pausa 0.8] Por", "quatro [pausa 0.8] ônibus usados. Por")),
    Mutation("roteiro-sem-pausa", "roteiro", "pausas", "capítulo sem pausa dramática",
             _rep("roteiro", " [pausa 1.0]", "")),
    Mutation("roteiro-sem-pergunta", "roteiro", "primeiro-minuto", "abertura sem pergunta",
             _rep("roteiro", "mudou de cor?", "mudou de cor.")),
    Mutation("roteiro-lenda-sem-ressalva", "roteiro", "nao-confirmado", "lenda contada como fato",
             _rep("roteiro", "Segundo a tradição, o nome teria vindo", "O nome veio")),
    Mutation("roteiro-grafia-tts", "roteiro", "tts", "sigla emendada pelo TTS",
             _rep("roteiro", "os herdeiros venderam a empresa. [pausa", "os herdeiros da Memória S.A. E a empresa. [pausa")),
    Mutation("titulo-sem-pergunta", "titulo", "titulo", "título afirmativo",
             lambda c: setattr(c, "titulo", "A Viação Exemplo repintou a frota.")),
    Mutation("titulo-numero-inventado", "titulo", "titulo", "número que não está nos fatos",
             lambda c: setattr(c, "titulo", "Por que a Viação Exemplo repintou a frota em 1999?")),
    Mutation("titulo-afirma-lenda", "titulo", "titulo-nao-confirmado", "título dá a lenda como certa",
             lambda c: setattr(c, "titulo", "A lama das estradas de terra deu o nome à empresa?")),
    Mutation("cena-ancora-inexistente", "cenas", "ancora", "âncora que a narração não diz",
             lambda c: c.cenas["scenes"][0]["beats"][0].update(at="frase que ninguém falou")),
    Mutation("cena-numero-fora-dos-fatos", "cenas", "numero", "número na tela que os fatos não têm",
             lambda c: c.cenas["scenes"][0]["beats"][0].update(text="1999")),
    Mutation("cena-texto-longo", "cenas", "texto", "frase inteira na tela",
             lambda c: c.cenas["scenes"][4]["beats"][0].update(text="A EMPRESA CRESCEU MUITO DEPOIS DA VENDA E DA REPINTURA")),
    Mutation("cena-foto-sem-credito", "cenas", "legenda", "foto sem crédito no manifesto nem na legenda",
             lambda c: (_scene(1, caption="")(c), c.assets.update({"foto-onibus": Asset("foto-onibus", "photo", "onibus.jpg", "")}))),
    Mutation("cena-ilustracao-sem-rotulo", "cenas", "legenda", "ilustração apresentada como foto",
             _scene(2, caption="garagem antiga")),
    Mutation("cena-asset-inexistente", "cenas", "asset", "imagem que não está no manifesto",
             lambda c: c.cenas["scenes"][1]["background"].update(asset="foto-fantasma")),
    Mutation("cena-fato-inexistente", "cenas", "fatos", "cena cita fato que não existe", _scene(0, facts=["F42"])),
    Mutation("cena-campo-extra", "cenas", "schema", "campo fora do schema", _scene(0, cor="azul")),
    Mutation("imagem-figurinha-sem-fundo-verde", "imagens_prompts", "figurinha", "figurinha que não pode ser recortada",
             _rep("imagens", "chave antiga sobre fundo verde chapado", "chave antiga sobre fundo branco")),
    Mutation("imagem-capitulo-sem-bloco", "imagens_prompts", "cobertura", "capítulo do roteiro sem imagens",
             lambda c: setattr(c, "imagens", _imagem_bloco(1))),
    Mutation("imagem-pede-logotipo", "imagens_prompts", "prompt", "prompt que pede logotipo (a IA erra letras)",
             _rep("imagens", "Garagem antiga ao entardecer, ilustração editorial, sem texto.", "Fachada com o logotipo da empresa.")),
    Mutation("imagem-bloco-fora-de-capitulo", "imagens_prompts", "capitulo", "bloco antes de qualquer capítulo",
             lambda c: setattr(c, "imagens", "### ia-solto · illustration · 16:9\nCena, sem texto.\n" + c.imagens)),
)  # fmt: skip


# --- recuperação (RAG) -------------------------------------------------------------------------------------

NOMES = ("Cantagalo", "Estrela do Vale", "Rio Claro", "Pedra Azul", "Aurora", "Serra Verde", "Tupã", "Horizonte",
         "Caravela", "Ouro Fino", "Mantiqueira", "Sol Nascente", "Pioneira", "Vale do Sul", "Brasa", "Ipê")  # fmt: skip
SOBRENOMES = ("Moreira", "Duarte", "Salles", "Nogueira", "Prado", "Teixeira", "Barros", "Lacerda")


@dataclass(frozen=True)
class RagQuery:
    question: str
    gold: str  # trecho único que contém a resposta


def rag_corpus(companies: int = 12, seed: int = 7) -> tuple[str, list[RagQuery]]:
    """Dossiê sintético com várias empresas de vocabulário parecido (só o nome e os dados distinguem) + perguntas.

    Cada pergunta é reescrita (sinônimos, outra ordem) para não ser cópia do trecho. É um teste controlado e
    fácil de propósito: serve para detectar regressão do recuperador, não para estimar desempenho em dossiês reais.
    """
    rng = random.Random(seed)
    names = rng.sample(NOMES, companies)
    parts, queries = ["# Dossiê — empresas de ônibus do interior\n"], []
    for name in names:
        year, sold = rng.randint(1930, 1965), rng.randint(1970, 2005)
        fleet, price = rng.randint(3, 12), rng.randint(2, 90)
        founders = rng.choice(SOBRENOMES)
        route = rng.choice(NOMES)
        facts = [
            (
                f"A Viação {name} foi fundada em {year} pelos irmãos {founders}, com {fleet} ônibus usados.",
                f"fundada em {year} pelos irmãos {founders}",
                f"quem criou a {name} e com quantos veículos começou?",
            ),
            (
                f"Em {sold} os herdeiros venderam a {name} por cerca de R$ {price} milhões a um grupo do Sul.",
                f"venderam a {name} por cerca de R$ {price} milhões",
                f"por quanto a {name} mudou de mãos e em que ano?",
            ),
            (
                f"A linha principal da {name} ligava a cidade de {route} à capital, em oito horas de estrada de terra.",
                f"linha principal da {name} ligava a cidade de {route}",
                f"qual era o trajeto mais importante da {name}?",
            ),
            (
                f"Segundo a tradição oral, o nome {name} teria vindo de um fazendeiro, sem registro escrito disso.",
                f"nome {name} teria vindo de um fazendeiro",
                f"o que se conta sobre a origem do nome {name}?",
            ),
            (
                f"A frota da {name} foi repintada de vermelho e creme no ano seguinte à venda, mantendo o nome antigo.",
                f"frota da {name} foi repintada de vermelho e creme",
                f"de que cores ficaram os ônibus da {name} depois da mudança?",
            ),
        ]
        parts.append(f"## Viação {name}\n")
        for text, gold, question in facts:
            parts.append(text + " Os registros da época são escassos e divergem em detalhes menores.\n")
            queries.append(RagQuery(question, gold))
    return "\n".join(parts), queries


def rag_metrics(retriever: Retriever, chunks: list[Chunk], queries: list[RagQuery], ks=(1, 3, 5)) -> dict:
    ranks = []
    for q in queries:
        hits = retriever.search(q.question, max(ks) * 4)
        pos = next((n for n, h in enumerate(hits, 1) if q.gold in h.chunk.text), None)
        ranks.append(pos)
    out = {f"recall@{k}": sum(1 for r in ranks if r and r <= k) / len(ranks) for k in ks}
    out["mrr"] = sum(1 / r for r in ranks if r) / len(ranks)
    return out


class _FirstChunks:
    """Linha de base sem recuperação: devolve os primeiros trechos, na ordem do documento."""

    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks

    def search(self, query: str, k: int = 5):
        from .rag import Hit

        return [Hit(c, 0.0) for c in self.chunks[:k]]


def rag_eval(companies: int = 12, seed: int = 7, extra: dict[str, RetrieverFactory] | None = None) -> dict:
    """`extra`: outros recuperadores a medir nas mesmas perguntas (só informativo, não entra no piso)."""
    text, queries = rag_corpus(companies, seed)
    chunks = chunk_text(text, target=350, overlap=80)
    missing = [q.gold for q in queries if not any(q.gold in c.text for c in chunks)]
    if missing:  # um trecho de resposta cortado ao meio invalidaria a pergunta
        raise AssertionError(f"resposta partida entre trechos: {missing[:2]}")
    return {
        "perguntas": len(queries),
        "trechos": len(chunks),
        "bm25": rag_metrics(BM25(chunks), chunks, queries),
        "sem_recuperacao": rag_metrics(_FirstChunks(chunks), chunks, queries),
        "extra": {name: rag_metrics(make(chunks), chunks, queries) for name, make in (extra or {}).items()},
    }


RAG_MIN_RECALL_AT_5 = 0.95  # piso de regressão do recuperador no conjunto sintético (medido: 1,00)


@dataclass
class EvalReport:
    clean_errors: list[str]
    results: list[dict]
    rag: dict = field(default_factory=dict)

    @property
    def rag_ok(self) -> bool:
        if not self.rag:
            return True
        b, base = self.rag["bm25"], self.rag["sem_recuperacao"]
        return b["recall@5"] >= RAG_MIN_RECALL_AT_5 and b["recall@3"] > base["recall@3"]

    @property
    def caught(self) -> int:
        return sum(1 for r in self.results if r["detectada"])

    @property
    def total(self) -> int:
        return len(self.results)

    @property
    def rate(self) -> float:
        return self.caught / self.total if self.total else 0.0

    @property
    def ok(self) -> bool:
        return not self.clean_errors and self.caught == self.total and self.rag_ok

    def markdown(self) -> str:
        lines = [
            f"# Avaliação por mutação — {self.caught}/{self.total} falhas detectadas ({self.rate:.0%})",
            "",
            f"Falsos alarmes no conjunto limpo: {len(self.clean_errors)}",
            "",
            "| mutação | estágio | esperado | detectada | o que imita |",
            "|---|---|---|---|---|",
        ]
        for r in self.results:
            mark = "sim" if r["detectada"] else "**NÃO**"
            lines.append(f"| {r['id']} | {r['estagio']} | {r['esperado']} | {mark} | {r['imita']} |")
        if self.rag:
            b, base = self.rag["bm25"], self.rag["sem_recuperacao"]
            lines += [
                "",
                f"## Recuperação — {self.rag['perguntas']} perguntas, {self.rag['trechos']} trechos",
                "",
                "| método | recall@1 | recall@3 | recall@5 | MRR |",
                "|---|---|---|---|---|",
                f"| BM25 | {b['recall@1']:.2f} | {b['recall@3']:.2f} | {b['recall@5']:.2f} | {b['mrr']:.2f} |",
                *(
                    f"| {n} | {m['recall@1']:.2f} | {m['recall@3']:.2f} | {m['recall@5']:.2f} | {m['mrr']:.2f} |"
                    for n, m in self.rag.get("extra", {}).items()
                ),
                "| sem recuperação (primeiros trechos) "
                + f"| {base['recall@1']:.2f} | {base['recall@3']:.2f} | {base['recall@5']:.2f} | {base['mrr']:.2f} |",
            ]
        return "\n".join(lines)


def run_eval(
    mutations: tuple[Mutation, ...] = MUTATIONS, retrievers: dict[str, RetrieverFactory] | None = None
) -> EvalReport:
    clean = [f"{s}/{i.line()}" for s, i in run_validators(Case())]
    results = []
    for m in mutations:
        case = copy.deepcopy(Case())
        m.apply(case)
        found = run_validators(case)
        hit = any(s == m.stage and i.code == m.expect for s, i in found)
        results.append(
            {
                "id": m.id,
                "estagio": m.stage,
                "esperado": m.expect,
                "detectada": hit,
                "imita": m.why,
                "erros": [f"{s}/{i.code}" for s, i in found],
            }
        )
    return EvalReport(clean, results, rag_eval(extra=retrievers))
