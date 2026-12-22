"""Estágio `fatos`: dossiê de pesquisa -> fatos.md com trecho literal e fonte em cada afirmação."""

from __future__ import annotations

import json
import re
from importlib import resources

from ..adapters import StageContext, StageResult
from ..llm import LLMProvider
from ..validators import FatosRules, Issue, blocking, parse_facts, validate_fatos
from .base import generate_validated, read_text_tolerant

BODY = re.compile(r"<fatos>(.*?)</fatos>", re.DOTALL)


class FatosValidationFailed(RuntimeError):
    def __init__(self, issues: list[Issue], draft: str):
        self.issues, self.draft = issues, draft
        super().__init__("fatos reprovados nos validadores:\n" + "\n".join(i.line() for i in issues))


def system_prompt() -> str:
    return resources.files("memoria_pipeline").joinpath("prompts/fatos_system.md").read_text(encoding="utf-8")


def parse_reply(text: str) -> str:
    m = BODY.search(text)
    if not m:
        raise ValueError("resposta sem bloco <fatos>")
    return m.group(1).strip() + "\n"


class FatosAgent:
    def __init__(self, provider: LLMProvider, rules: FatosRules | None = None, max_attempts: int = 3):
        self.provider, self.rules, self.max_attempts = provider, rules or FatosRules(), max_attempts

    @staticmethod
    def _prompt(dossie: str, feedback: list[str], draft: str | None, issues: list[Issue]) -> str:
        parts = ["# dossie.md\n\n" + dossie.strip()]
        if feedback:
            parts.append(
                "# Notas do revisor humano (rejeição anterior)\n\n" + "\n".join(f"- {n}" for n in feedback)
            )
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

        gen = generate_validated(
            self.provider,
            system_prompt(),
            self._prompt(dossie, ctx.feedback, None, []),
            lambda draft, problems: self._prompt(dossie, ctx.feedback, draft, problems),
            parse_reply,
            lambda md: validate_fatos(md, dossie, self.rules),
            lambda md: md,
            self.max_attempts,
        )
        out = ctx.video_dir / "pesquisa"
        (out / "fatos.validacao.json").write_text(
            json.dumps({"tentativas": gen.attempts}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if not gen.ok:
            (out / "fatos.rascunho.md").write_text(gen.value or "", encoding="utf-8")
            raise FatosValidationFailed(blocking(gen.issues) or gen.issues, gen.value or "")

        assert gen.value is not None
        (out / "fatos.md").write_text(gen.value, encoding="utf-8")
        warns = [i.line() for i in gen.issues]
        return StageResult(
            artifacts=["pesquisa/fatos.md", "pesquisa/fatos.validacao.json"],
            cost=gen.cost,
            note=f"{len(parse_facts(gen.value))} fatos; {len(gen.attempts)} tentativa(s)"
            + (f"; avisos: {warns}" if warns else ""),
        )
