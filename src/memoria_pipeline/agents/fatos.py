"""Estágio `fatos`: dossiê de pesquisa -> fatos.md com trecho literal e fonte em cada afirmação."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from importlib import resources

from ..adapters import StageContext, StageResult
from ..llm import LLMProvider, LLMRequest
from ..rag import BM25, Chunk, Retriever, chunk_of, chunk_text, locate
from ..state import Cost
from ..validators import FACT_FULL, FatosRules, Issue, blocking, parse_facts, validate_fatos
from .base import generate_validated, previous_version, read_text_tolerant, review_parts

BODY = re.compile(r"<fatos>(.*?)</fatos>", re.DOTALL)
QUERIES = re.compile(r"<consultas>(.*?)</consultas>", re.DOTALL)
MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*\S)\s*$", re.MULTILINE)


class FatosValidationFailed(RuntimeError):
    def __init__(self, issues: list[Issue], draft: str):
        self.issues, self.draft = issues, draft
        super().__init__("fatos reprovados nos validadores:\n" + "\n".join(i.line() for i in issues))


def system_prompt() -> str:
    return resources.files("memoria_pipeline").joinpath("prompts/fatos_system.md").read_text(encoding="utf-8")


def consultas_prompt() -> str:
    return (
        resources.files("memoria_pipeline")
        .joinpath("prompts/fatos_consultas_system.md")
        .read_text(encoding="utf-8")
    )


def parse_queries(text: str) -> list[str]:
    m = QUERIES.search(text)
    lines = (m.group(1) if m else text).splitlines()
    out = [re.sub(r"^\s*(?:[-*]|\d+[.)])\s*", "", ln).strip() for ln in lines]
    return [q for q in dict.fromkeys(out) if len(q.split()) >= 2][:25]


def parse_reply(text: str) -> str:
    m = BODY.search(text)
    if not m:
        raise ValueError("resposta sem bloco <fatos>")
    return m.group(1).strip() + "\n"


class FatosAgent:
    def __init__(
        self,
        provider: LLMProvider,
        rules: FatosRules | None = None,
        max_attempts: int = 3,
        rag: str = "auto",  # "auto": só dossiês longos; "on"; "off" (dossiê inteiro no prompt)
        rag_min_chars: int = 20_000,
        top_k: int = 4,
        context_chars: int = 40_000,
        retriever: Callable[[list[Chunk]], Retriever] = BM25,
    ):
        self.provider, self.rules, self.max_attempts = provider, rules or FatosRules(), max_attempts
        self.rag, self.rag_min_chars, self.top_k = rag, rag_min_chars, top_k
        self.context_chars, self.make_retriever = context_chars, retriever

    def _use_rag(self, dossie: str) -> bool:
        return self.rag == "on" or (self.rag == "auto" and len(dossie) >= self.rag_min_chars)

    def _retrieve(self, dossie: str, tema: str, feedback: list[str], cost: Cost):
        """Consultas (modelo + títulos do dossiê) → trechos mais relevantes, em ordem de aparição."""
        chunks = chunk_text(dossie)
        index = self.make_retriever(chunks)
        headings = list(dict.fromkeys(m.group(1) for m in MD_HEADING.finditer(dossie)))
        user = f"Tema: {tema}\n\nTítulos do dossiê:\n" + "\n".join(f"- {h}" for h in headings[:60])
        if feedback:
            user += "\n\nNotas do revisor humano:\n" + "\n".join(f"- {n}" for n in feedback)
        resp = self.provider.complete(LLMRequest(consultas_prompt(), user, max_tokens=4000, effort="low"))
        cost.add(resp.cost())
        queries = list(dict.fromkeys(parse_queries(resp.text) + [h for h in headings if len(h.split()) >= 2]))
        found = [index.search(q, self.top_k) for q in queries]
        picked: dict[str, Chunk] = {}
        size = 0
        for rank in range(self.top_k):  # rodadas: o 1º de cada consulta entra antes do 2º de qualquer uma
            for hits in found:
                if rank < len(hits) and hits[rank].chunk.id not in picked:
                    c = hits[rank].chunk
                    if size + len(c.text) > self.context_chars:
                        continue
                    picked[c.id] = c
                    size += len(c.text)
        ordered = sorted(picked.values(), key=lambda c: c.start)
        return chunks, ordered, queries, getattr(index, "name", type(index).__name__)

    @staticmethod
    def _context(dossie: str, retrieved: list[Chunk] | None) -> str:
        if retrieved is None:
            return "# dossie.md\n\n" + dossie.strip()
        body = "\n\n".join(f"[{c.id}{' · ' + c.heading if c.heading else ''}]\n{c.text}" for c in retrieved)
        return (
            "# Trechos recuperados do dossiê\n\n"
            "Você vê só os trechos mais relevantes, não o dossiê inteiro. Os marcadores [C000 · seção] não fazem "
            "parte do texto: nunca os copie para dentro de «…». Cada «trecho literal» deve vir de um único trecho "
            "recuperado.\n\n" + body
        )

    @staticmethod
    def _prompt(
        dossie: str,
        feedback: list[str],
        draft: str | None,
        issues: list[Issue],
        retrieved: list[Chunk] | None = None,
        previous: str = "",
    ) -> str:
        parts = [FatosAgent._context(dossie, retrieved)]
        parts += review_parts(feedback, "" if draft else previous)
        if draft:
            parts.append("# Rascunho anterior\n\n" + draft.strip())
            parts.append(
                "# Problemas encontrados pelos validadores\n\n"
                + "\n".join(f"- {i.line()}" for i in issues)
                + "\n\nCorrija todos e devolva o fatos.md completo dentro de <fatos>."
            )
        else:
            parts.append("Escreva o fatos.md.")
        return "\n\n".join(parts)

    def __call__(self, ctx: StageContext) -> StageResult:
        dossie_path = ctx.video_dir / "pesquisa" / "dossie.md"
        if not dossie_path.exists():
            raise FileNotFoundError(f"{dossie_path} não existe: faça o dossiê antes")
        dossie = read_text_tolerant(dossie_path)

        cost, rag_report = Cost(), {"modo": "dossiê inteiro", "caracteres_dossie": len(dossie)}
        chunks: list[Chunk] = []
        retrieved: list[Chunk] | None = None
        if self._use_rag(dossie):
            tema = ctx.state.tema if getattr(ctx, "state", None) else ctx.slug
            chunks, retrieved, queries, method = self._retrieve(dossie, tema, ctx.feedback, cost)
            rag_report = {
                "modo": f"rag-{method}",
                "caracteres_dossie": len(dossie),
                "caracteres_contexto": sum(len(c.text) for c in retrieved),
                "trechos_total": len(chunks),
                "trechos_enviados": len(retrieved),
                "consultas": queries,
            }

        gen = generate_validated(
            self.provider,
            system_prompt(),
            self._prompt(
                dossie,
                ctx.feedback,
                None,
                [],
                retrieved,
                previous_version(ctx.video_dir / "pesquisa" / "fatos.md", ctx.feedback),
            ),
            lambda draft, problems: self._prompt(dossie, ctx.feedback, draft, problems, retrieved),
            parse_reply,
            lambda md: validate_fatos(md, dossie, self.rules),
            lambda md: md,
            self.max_attempts,
        )
        cost.add(gen.cost)
        out = ctx.video_dir / "pesquisa"
        (out / "fatos.validacao.json").write_text(
            json.dumps({"tentativas": gen.attempts, "rag": rag_report}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if not gen.ok:
            (out / "fatos.rascunho.md").write_text(gen.value or "", encoding="utf-8")
            raise FatosValidationFailed(blocking(gen.issues) or gen.issues, gen.value or "")

        assert gen.value is not None
        (out / "fatos.md").write_text(gen.value, encoding="utf-8")
        sent = retrieved or []
        sources = []
        for line in gen.value.splitlines():
            m = FACT_FULL.match(line)
            if not m:
                continue
            fid, pos = m["id"], locate(dossie, m["quote"])
            chunk = chunk_of(chunks, pos[0]) if (pos and chunks) else None
            sources.append(
                {
                    "fato": fid,
                    "trecho": chunk.id if chunk else None,
                    "posicao": list(pos) if pos else None,
                    "recuperado": any(c.start <= pos[0] and pos[1] <= c.end for c in sent)
                    if (pos and chunks)
                    else None,
                }
            )
        (out / "fatos.fontes.json").write_text(
            json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        warns = [i.line() for i in gen.issues]
        mode = f"; {rag_report['modo']}" + (
            f" ({rag_report['trechos_enviados']}/{rag_report['trechos_total']} trechos)" if retrieved else ""
        )
        return StageResult(
            artifacts=["pesquisa/fatos.md", "pesquisa/fatos.validacao.json", "pesquisa/fatos.fontes.json"],
            cost=cost,
            note=f"{len(parse_facts(gen.value))} fatos; {len(gen.attempts)} tentativa(s)"
            + mode
            + (f"; avisos: {warns}" if warns else ""),
        )
