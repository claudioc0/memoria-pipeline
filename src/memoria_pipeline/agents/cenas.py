"""Estágio `cenas` (por capítulo): narração + fatos + imagens -> `cenas.json` validado.

E o adaptador `montagem`: compila a spec em um projeto HyperFrames (determinístico, sem LLM).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from importlib import resources
from pathlib import Path

from ..adapters import StageContext, StageResult
from ..compiler import HYPERFRAMES, compile_chapter
from ..critic import VisualCritic
from ..llm import LLMProvider
from ..scenes import Asset, ChapterScenes, SceneRules, Timing, load_timing, parse_spec, validate_scenes
from ..state import Cost
from ..validators import Issue, blocking
from .base import Generation, generate_validated, previous_version, read_text_tolerant, review_parts


class ScenesValidationFailed(RuntimeError):
    def __init__(self, issues: list[Issue], draft: str):
        self.issues, self.draft = issues, draft
        super().__init__("cenas reprovadas nos validadores:\n" + "\n".join(i.line() for i in issues))


def system_prompt() -> str:
    return resources.files("memoria_pipeline").joinpath("prompts/cenas_system.md").read_text(encoding="utf-8")


def load_assets(video_dir: Path) -> dict[str, Asset]:
    manifest = video_dir / "imagens" / "manifest.json"
    if not manifest.exists():
        return {}
    rows = json.loads(manifest.read_bytes().decode("utf-8-sig"))
    return {r["id"]: Asset(r["id"], r["kind"], r["file"], r.get("credit", "")) for r in rows}


def narration_by_sentence(timing: Timing) -> str:
    lines, buf, start = [], [], 0.0
    for w in timing.palavras:
        if not buf:
            start = w.inicio
        buf.append(w.palavra)
        if w.palavra.rstrip().endswith((".", "?", "!")):
            lines.append(f"[{start:6.2f}s] {' '.join(buf)}")
            buf = []
    if buf:
        lines.append(f"[{start:6.2f}s] {' '.join(buf)}")
    return "\n".join(lines)


def _timing_path(ctx: StageContext) -> Path:
    return ctx.video_dir / "capitulos" / (ctx.item or "") / "audio" / "timing.json"


class CenasAgent:
    def __init__(self, provider: LLMProvider, rules: SceneRules | None = None, max_attempts: int = 3):
        self.provider, self.rules, self.max_attempts = provider, rules, max_attempts

    @staticmethod
    def _prompt(
        item: str,
        narration: str,
        duration: float,
        fatos: str,
        assets: dict[str, Asset],
        feedback: list[str],
        draft: str | None,
        issues: list[Issue],
        previous: str = "",
    ) -> str:
        manifest = (
            "\n".join(
                f"- {a.id} ({a.kind}){' · crédito: ' + a.credit if a.credit else ''}" for a in assets.values()
            )
            or "(vazio: use só fundos sólidos, ícones e texto)"
        )
        parts = [
            f"# Capítulo {item} — duração {duration:.1f}s\n\n## Narração\n{narration}",
            "## fatos.md\n\n" + fatos.strip(),
            "## Imagens disponíveis\n" + manifest,
        ]
        parts += review_parts(feedback, "" if draft else previous, "##")
        if draft:
            parts.append("## Rascunho anterior\n\n" + draft.strip())
            parts.append(
                "## Problemas encontrados (validadores e revisão visual)\n\n"
                + "\n".join(f"- {i.line()}" for i in issues)
                + "\n\nCorrija todos e devolva o bloco <cenas> completo."
            )
        else:
            parts.append(f'Descreva as cenas do capítulo "{item}".')
        return "\n\n".join(parts)

    def _generate(self, ctx: StageContext, draft: str | None = None, issues: list[Issue] | None = None):
        item = ctx.item or ""
        tpath = _timing_path(ctx)
        if not tpath.exists():
            raise FileNotFoundError(f"{tpath} não existe: gere a narração antes")
        timing = load_timing(tpath)
        fatos_path = ctx.video_dir / "pesquisa" / "fatos.md"
        fatos = read_text_tolerant(fatos_path) if fatos_path.exists() else ""
        assets = load_assets(ctx.video_dir)
        narration = narration_by_sentence(timing)

        def validate(spec: ChapterScenes) -> list[Issue]:
            return validate_scenes(spec, timing, fatos, assets, self.rules)[1]

        previous = previous_version(ctx.video_dir / "capitulos" / item / "cenas.json", ctx.feedback)

        def prompt(d: str | None, probs: list[Issue]) -> str:
            return self._prompt(
                item, narration, timing.duracao, fatos, assets, ctx.feedback, d, probs, previous
            )

        return generate_validated(
            self.provider,
            system_prompt(),
            prompt(draft, issues or []),
            prompt,
            parse_spec,
            validate,
            lambda spec: spec.model_dump_json(indent=1),
            self.max_attempts,
        )

    def revise(self, ctx: StageContext, spec: ChapterScenes, notes: list[Issue]) -> Generation[ChapterScenes]:
        """Corrige a spec atual a partir de notas (crítico visual); o resultado passa pelos mesmos validadores."""
        return self._generate(ctx, spec.model_dump_json(indent=1), notes)

    def __call__(self, ctx: StageContext) -> StageResult:
        item = ctx.item or ""
        gen = self._generate(ctx)
        out_dir = ctx.video_dir / "capitulos" / item
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "cenas.validacao.json").write_text(
            json.dumps({"tentativas": gen.attempts}, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if not gen.ok or gen.value is None:
            draft = gen.value.model_dump_json(indent=1) if gen.value else ""
            (out_dir / "cenas.rascunho.json").write_text(draft, encoding="utf-8")
            raise ScenesValidationFailed(blocking(gen.issues) or gen.issues, draft)
        (out_dir / "cenas.json").write_text(gen.value.model_dump_json(indent=1), encoding="utf-8")
        warns = [i.line() for i in gen.issues]
        return StageResult(
            artifacts=[f"capitulos/{item}/cenas.json", f"capitulos/{item}/cenas.validacao.json"],
            cost=gen.cost,
            note=f"{len(gen.value.scenes)} cenas; {len(gen.attempts)} tentativa(s)"
            + (f"; avisos: {warns}" if warns else ""),
        )


Checker = Callable[[Path], tuple[bool, str]]


def hyperframes_check(project: Path) -> tuple[bool, str]:
    """Roda `hyperframes check` no projeto compilado (precisa de rede na primeira vez: npx baixa a ferramenta)."""
    npx = shutil.which("npx")  # no Windows é npx.cmd: subprocess não o acha pelo nome simples
    if npx is None:
        return False, "npx não encontrado no PATH (instale o Node.js)"
    env = dict(os.environ)
    if tmp := os.environ.get("MEMORIA_RENDER_TMP"):  # frames e temporários grandes fora do disco do sistema
        env.update(TMP=tmp, TEMP=tmp)
    proc = subprocess.run(
        [npx, "--yes", HYPERFRAMES, "check"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
        check=False,
    )
    return proc.returncode == 0, (proc.stdout + proc.stderr)[-3000:]


class VisualReviewFailed(RuntimeError):
    def __init__(self, issues: list[Issue], rounds: int):
        self.issues, self.rounds = issues, rounds
        super().__init__(
            f"crítico visual reprovou após {rounds} rodada(s):\n" + "\n".join(i.line() for i in issues)
        )


class MontagemAdapter:
    """Compila `cenas.json` em `capitulos/NN/composicao/`.

    Com `checker`, falha se o `hyperframes check` falhar. Com `critic` + `reviser`, renderiza quadros, pede
    o parecer visual e devolve os erros ao agente de cenas, por até `max_rounds` correções.
    """

    def __init__(
        self,
        checker: Checker | None = None,
        critic: VisualCritic | None = None,
        reviser: CenasAgent | None = None,
        max_rounds: int = 3,
    ):
        if critic is not None and reviser is None:
            raise ValueError("o crítico visual precisa do agente de cenas para aplicar as correções")
        self.checker, self.critic, self.reviser, self.max_rounds = checker, critic, reviser, max_rounds

    def _compile(
        self, ctx: StageContext, spec: ChapterScenes, chap: Path, fatos: str, assets, timing: Timing
    ):
        res = compile_chapter(
            spec,
            timing,
            assets,
            fatos,
            chap / "composicao",
            asset_root=ctx.video_dir / "imagens",
            narration=chap / "audio" / "narracao.wav",
        )
        if self.checker is not None:
            ok, log = self.checker(chap / "composicao")
            if not ok:
                raise RuntimeError(f"hyperframes check falhou:\n{log}")
        return res

    def __call__(self, ctx: StageContext) -> StageResult:
        item = ctx.item or ""
        chap = ctx.video_dir / "capitulos" / item
        spec = ChapterScenes.model_validate_json((chap / "cenas.json").read_bytes().decode("utf-8-sig"))
        fatos_path = ctx.video_dir / "pesquisa" / "fatos.md"
        fatos = read_text_tolerant(fatos_path) if fatos_path.exists() else ""
        assets, timing = load_assets(ctx.video_dir), load_timing(chap / "audio" / "timing.json")
        res = self._compile(ctx, spec, chap, fatos, assets, timing)
        note = f"{len(res.scenes)} cenas compiladas" + ("; check ok" if self.checker else "")
        cost, rounds = Cost(), []
        if self.critic is not None and self.reviser is not None:
            for rnd in range(self.max_rounds + 1):
                scenes = validate_scenes(spec, timing, fatos, assets, self.reviser.rules)[0]
                review = self.critic.review(
                    chap / "composicao",
                    spec,
                    scenes,
                    chap / "critica" / f"rodada-{rnd}",
                    ", ".join(f"{a.id} ({a.kind})" for a in assets.values()),
                )
                cost.add(review.cost)
                rounds.append(
                    {
                        "rodada": rnd,
                        "aprovado": review.approved,
                        "erros": [i.line() for i in review.issues],
                        "avisos": [i.line() for i in review.notes],
                    }
                )
                if review.approved or rnd == self.max_rounds:
                    break
                gen = self.reviser.revise(ctx, spec, review.issues)
                cost.add(gen.cost)
                if not gen.ok or gen.value is None:
                    break  # a correção não passou nos validadores: mantém a spec anterior e reporta
                spec = gen.value
                (chap / "cenas.json").write_text(spec.model_dump_json(indent=1), encoding="utf-8")
                res = self._compile(ctx, spec, chap, fatos, assets, timing)
            (chap / "critica.json").write_text(
                json.dumps({"rodadas": rounds}, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            if not rounds[-1]["aprovado"]:
                raise VisualReviewFailed([Issue("visual", m) for m in rounds[-1]["erros"]], len(rounds) - 1)
            note += f"; crítico visual aprovou após {len(rounds) - 1} correção(ões)"
        arts = [f"capitulos/{item}/composicao/{f}" for f in res.files]
        if rounds:
            arts.append(f"capitulos/{item}/critica.json")
        return StageResult(artifacts=arts, cost=cost, note=note)
