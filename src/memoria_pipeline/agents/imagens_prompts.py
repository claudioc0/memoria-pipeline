"""Estágio `imagens_prompts`: roteiro + fatos -> `imagens/prompts.md` no formato que o estágio `imagens` consome.

O mesmo laço dos outros agentes: pede, valida com código, devolve o rascunho e os problemas ao modelo. A validação
usa o próprio parser do estágio `imagens` (um formato só), então o que passa aqui nunca falha lá por formato.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib import resources

from ..adapters import StageContext, StageResult
from ..imagens import DEFAULT_MAX_IMAGES, parse_prompts
from ..llm import LLMProvider
from ..validators import Issue, blocking, paragraphs, split_body, strip_citations
from .base import generate_validated, previous_version, read_text_tolerant, review_parts

PROMPTS = re.compile(r"<prompts>(.*?)</prompts>", re.DOTALL)
GREEN = re.compile(r"fundo\s+verde|green\s+background", re.IGNORECASE)


@dataclass
class ImagePromptRules:
    min_illustrations: int = 2  # por capítulo
    min_stickers: int = 2  # por capítulo (padrão do canal: >=2 figurinhas por capítulo)
    max_images: int = (
        DEFAULT_MAX_IMAGES  # ilustrações + figurinhas: o teto do estágio imagens (falhar aqui é mais barato)
    )


class ImagePromptsFailed(RuntimeError):
    def __init__(self, issues: list[Issue], draft: str):
        self.issues, self.draft = issues, draft
        super().__init__(
            "prompts de imagem reprovados nos validadores:\n" + "\n".join(i.line() for i in issues)
        )


def system_prompt() -> str:
    return (
        resources.files("memoria_pipeline")
        .joinpath("prompts/imagens_prompts_system.md")
        .read_text(encoding="utf-8")
    )


def parse_reply(text: str) -> str:
    m = PROMPTS.search(text)
    if not m:
        raise ValueError("resposta sem bloco <prompts>")
    return m.group(1).strip() + "\n"


def validate_prompts(text: str, chapters: set[int], rules: ImagePromptRules | None = None) -> list[Issue]:
    rules = rules or ImagePromptRules()
    specs, problems = parse_prompts(text)
    issues = [Issue("prompt", p) for p in problems]
    for s in specs:
        if s.chapter == 0:
            issues.append(Issue("capitulo", "bloco fora de um '## Capítulo N'", where=s.id))
        elif s.chapter not in chapters:
            issues.append(Issue("capitulo", f"capítulo {s.chapter} não existe no roteiro", where=s.id))
        if s.kind == "sticker" and not GREEN.search(s.prompt):
            issues.append(
                Issue("figurinha", "figurinha precisa de 'fundo verde' (recorte depois)", where=s.id)
            )
        if s.kind == "sticker" and s.aspect != "1:1":
            issues.append(Issue("figurinha", "figurinha deve ser 1:1", where=s.id))
    for ch in sorted(chapters):
        mine = [s for s in specs if s.chapter == ch]
        ill = sum(s.kind == "illustration" for s in mine)
        stk = sum(s.kind == "sticker" for s in mine)
        if ill < rules.min_illustrations:
            issues.append(
                Issue(
                    "cobertura",
                    f"{ill} ilustração(ões); mínimo {rules.min_illustrations}",
                    where=f"capítulo {ch}",
                )
            )
        if stk < rules.min_stickers:
            issues.append(
                Issue("cobertura", f"{stk} figurinha(s); mínimo {rules.min_stickers}", where=f"capítulo {ch}")
            )
    if len(specs) > rules.max_images:
        issues.append(
            Issue(
                "custo",
                f"{len(specs)} imagens (ilustrações + figurinhas) passam do teto de {rules.max_images}",
            )
        )
    return issues


class ImagePromptsAgent:
    def __init__(self, provider: LLMProvider, rules: ImagePromptRules | None = None, max_attempts: int = 3):
        self.provider, self.rules, self.max_attempts = provider, rules or ImagePromptRules(), max_attempts

    @staticmethod
    def _user_prompt(
        roteiro: str,
        fatos: str,
        style: str,
        feedback: list[str],
        draft: str | None,
        issues: list[Issue],
        previous: str = "",
    ) -> str:
        parts = ["# Roteiro\n\n" + roteiro.strip(), "# fatos.md\n\n" + fatos.strip()]
        if style:
            parts.append("# Guia de estilo do vídeo\n\n" + style.strip())
        parts += review_parts(feedback, "" if draft else previous)
        if draft:
            parts.append("# Rascunho anterior\n\n" + draft.strip())
            parts.append(
                "# Problemas encontrados pelos validadores\n\n"
                + "\n".join(f"- {i.line()}" for i in issues)
                + "\n\nCorrija todos e devolva o bloco <prompts> completo."
            )
        else:
            parts.append("Escreva os prompts de imagem de todos os capítulos.")
        return "\n\n".join(parts)

    def __call__(self, ctx: StageContext) -> StageResult:
        roteiro_path = ctx.video_dir / "roteiro.md"
        if not roteiro_path.exists():
            raise FileNotFoundError(f"{roteiro_path} não existe: rode o estágio 'roteiro' antes")
        roteiro = strip_citations(split_body(read_text_tolerant(roteiro_path)))
        chapters = {p.chapter for p in paragraphs(roteiro) if p.chapter}
        if not chapters:
            raise ValueError("roteiro sem capítulos '## Capítulo N'")
        fatos_path = ctx.video_dir / "pesquisa" / "fatos.md"
        fatos = read_text_tolerant(fatos_path) if fatos_path.exists() else ""
        style_path = ctx.video_dir / "imagens" / "estilo.md"
        style = read_text_tolerant(style_path) if style_path.exists() else ""

        previous = previous_version(ctx.video_dir / "imagens" / "prompts.md", ctx.feedback)
        gen = generate_validated(
            self.provider,
            system_prompt(),
            self._user_prompt(roteiro, fatos, style, ctx.feedback, None, [], previous),
            lambda draft, problems: self._user_prompt(roteiro, fatos, style, ctx.feedback, draft, problems),
            parse_reply,
            lambda text: validate_prompts(text, chapters, self.rules),
            lambda text: text,
            self.max_attempts,
        )
        out = ctx.video_dir / "imagens"
        out.mkdir(parents=True, exist_ok=True)
        draft = gen.value or ""
        report = {"tentativas": gen.attempts, "capitulos": sorted(chapters)}
        (out / "prompts.validacao.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if not gen.ok:
            (out / "prompts.rascunho.md").write_text(draft, encoding="utf-8")
            raise ImagePromptsFailed(blocking(gen.issues) or gen.issues, draft)
        (out / "prompts.md").write_text(draft, encoding="utf-8")
        specs, _ = parse_prompts(draft)
        return StageResult(
            artifacts=["imagens/prompts.md", "imagens/prompts.validacao.json"],
            cost=gen.cost,
            note=f"{len(gen.attempts)} tentativa(s); {sum(s.kind == 'illustration' for s in specs)} ilustrações, "
            f"{sum(s.kind == 'sticker' for s in specs)} figurinhas",
        )
