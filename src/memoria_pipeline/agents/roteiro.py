"""Estágio `roteiro`: fatos verificados -> roteiro com pausas, citações e título.

Fluxo: pede ao modelo, valida com código; se houver erro, uma nova requisição (sem histórico, com o rascunho
e a lista de problemas) pede a correção. Esgotadas as tentativas, o rascunho fica salvo e o estágio falha.
"""

from __future__ import annotations

import json
import re
from importlib import resources
from pathlib import Path

from ..adapters import StageContext, StageResult
from ..llm import LLMProvider, LLMRequest
from ..state import Cost
from ..validators import (
    Issue,
    RoteiroRules,
    blocking,
    paragraphs,
    parse_facts,
    parse_forbidden,
    split_body,
    strip_citations,
    validate_roteiro,
)

TITLE = re.compile(r"<titulo>(.*?)</titulo>", re.DOTALL)
BODY = re.compile(r"<roteiro>(.*?)</roteiro>", re.DOTALL)


class ValidationFailed(RuntimeError):
    def __init__(self, issues: list[Issue], draft: str):
        self.issues, self.draft = issues, draft
        super().__init__("roteiro reprovado nos validadores:\n" + "\n".join(i.line() for i in issues))


def system_prompt() -> str:
    return (
        resources.files("memoria_pipeline").joinpath("prompts/roteiro_system.md").read_text(encoding="utf-8")
    )


def parse_reply(text: str) -> tuple[str, str]:
    """Extrai (título, roteiro) da resposta; lança ValueError se o formato não foi seguido."""
    body = BODY.search(text)
    if not body:
        raise ValueError("resposta sem bloco <roteiro>")
    title = TITLE.search(text)
    return (title.group(1).strip() if title else ""), body.group(1).strip() + "\n"


class RoteiroAgent:
    def __init__(self, provider: LLMProvider, rules: RoteiroRules | None = None, max_attempts: int = 3):
        self.provider, self.rules, self.max_attempts = provider, rules, max_attempts

    def _rules_for(self, video_dir: Path) -> RoteiroRules:
        rules = self.rules or RoteiroRules()
        prohibited = video_dir / "proibidos.md"
        if prohibited.exists():
            extra = parse_forbidden(prohibited.read_text(encoding="utf-8"))
            rules = RoteiroRules(**{**rules.__dict__, "forbidden_terms": rules.forbidden_terms + extra})
        return rules

    @staticmethod
    def _user_prompt(fatos: str, feedback: list[str], draft: str | None, issues: list[Issue]) -> str:
        parts = ["# fatos.md\n\n" + fatos.strip()]
        if feedback:
            parts.append(
                "# Notas do revisor humano (rejeição anterior)\n\n" + "\n".join(f"- {n}" for n in feedback)
            )
        if draft:
            parts.append("# Rascunho anterior\n\n" + draft.strip())
            parts.append(
                "# Problemas encontrados pelos validadores\n\n"
                + "\n".join(f"- {i.line()}" for i in issues)
                + "\n\nCorrija todos e devolva o título e o roteiro completos no mesmo formato."
            )
        else:
            parts.append("Escreva o título e o roteiro.")
        return "\n\n".join(parts)

    def __call__(self, ctx: StageContext) -> StageResult:
        fatos_path = ctx.video_dir / "pesquisa" / "fatos.md"
        if not fatos_path.exists():
            raise FileNotFoundError(f"{fatos_path} não existe: rode o estágio 'fatos' antes")
        fatos = fatos_path.read_text(encoding="utf-8")
        if not parse_facts(fatos):
            raise ValueError("fatos.md sem nenhum fato no formato '- [F01] texto'")
        rules = self._rules_for(ctx.video_dir)

        total, draft, issues, title, attempts = Cost(), None, [], "", []
        system = system_prompt()
        for n in range(1, self.max_attempts + 1):
            resp = self.provider.complete(
                LLMRequest(system, self._user_prompt(fatos, ctx.feedback, draft, issues))
            )
            total.add(resp.cost())
            try:
                title, draft = parse_reply(resp.text)
                issues = validate_roteiro(draft, fatos, rules)
            except ValueError as exc:
                issues = [Issue("formato", str(exc))]
            attempts.append(
                {"tentativa": n, "problemas": [i.line() for i in issues], "request_id": resp.request_id}
            )
            if not blocking(issues):
                break

        report = {"tentativas": attempts, "palavras": sum(p.words for p in paragraphs(draft or ""))}
        (ctx.video_dir / "roteiro.validacao.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if blocking(issues):
            (ctx.video_dir / "roteiro.rascunho.md").write_text(draft or "", encoding="utf-8")
            raise ValidationFailed(blocking(issues), draft or "")

        front = ""
        existing = ctx.video_dir / "roteiro.md"
        if existing.exists():  # preserva o front matter (voz, motor…) que o humano configurou
            old = existing.read_text(encoding="utf-8")
            if old.startswith("---") and split_body(old) != old:
                front = old[: len(old) - len(split_body(old))]
        assert draft is not None
        (ctx.video_dir / "roteiro.md").write_text(front + strip_citations(draft), encoding="utf-8")
        (ctx.video_dir / "roteiro.fatos.json").write_text(
            json.dumps(
                [
                    {"capitulo": p.chapter, "inicio": p.text[:60], "fatos": list(p.cited)}
                    for p in paragraphs(draft)
                ],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        (ctx.video_dir / "titulo.txt").write_text(title + "\n", encoding="utf-8")
        warns = [i.line() for i in issues]
        return StageResult(
            artifacts=["roteiro.md", "roteiro.fatos.json", "roteiro.validacao.json", "titulo.txt"],
            cost=total,
            note=f"{len(attempts)} tentativa(s); título: {title}" + (f"; avisos: {warns}" if warns else ""),
        )
