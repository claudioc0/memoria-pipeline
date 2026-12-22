"""Adaptadores: o que de fato roda dentro de um estágio.

Um adaptador recebe um `StageContext` e devolve um `StageResult`. Estágios sem adaptador registrado viram
passos manuais: o grafo para num portão e pede ao humano que faça e aprove (como era o fluxo original).
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .stages import StageSpec
from .state import Cost, VideoState


@dataclass
class StageContext:
    spec: StageSpec
    item: str | None  # capítulo, nos estágios por capítulo
    slug: str
    video_dir: Path  # pasta de trabalho do vídeo
    feedback: list[str] = field(default_factory=list)  # notas de rejeição anteriores, para o agente
    state: VideoState | None = None  # instantâneo somente leitura


@dataclass
class StageResult:
    artifacts: list[str] = field(default_factory=list)  # caminhos relativos a video_dir
    cost: Cost | None = None
    note: str = ""


Adapter = Callable[[StageContext], StageResult]
Registry = dict[str, Adapter]


def stage_key(stage: str, item: str | None) -> str:
    return stage if item is None else f"{stage}:{item}"


class SubprocessAdapter:
    """Roda um ou mais comandos (scripts do pipeline original, ffmpeg, render) e coleta os arquivos produzidos.

    Placeholders nos argumentos e globs: {slug}, {item}, {video_dir}.
    """

    def __init__(
        self,
        steps: list[list[str]],
        cwd: Path | str,
        artifacts: list[str] | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
        artifact_root: Path | str | None = None,
    ):
        self.steps, self.cwd, self.artifacts, self.env, self.timeout = (
            steps,
            cwd,
            artifacts or [],
            env or {},
            timeout,
        )
        self.artifact_root = artifact_root

    def __call__(self, ctx: StageContext) -> StageResult:
        sub = {"slug": ctx.slug, "item": ctx.item or "", "video_dir": str(ctx.video_dir)}
        log_dir = ctx.video_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log = log_dir / f"{stage_key(ctx.spec.id, ctx.item).replace(':', '-')}.log"
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", **self.env}
        cwd = Path(str(self.cwd).format(**sub))
        root = Path(str(self.artifact_root).format(**sub)) if self.artifact_root else cwd
        with log.open("w", encoding="utf-8") as fh:
            for step in self.steps:
                argv = [a.format(**sub) for a in step]
                fh.write("$ " + " ".join(argv) + "\n")
                fh.flush()
                proc = subprocess.run(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    timeout=self.timeout,
                    check=False,
                )
                if proc.returncode != 0:
                    raise RuntimeError(f"comando saiu com {proc.returncode}: {' '.join(argv)} (log: {log})")
        found: list[str] = []
        for pattern in self.artifacts:
            found += [
                p.replace("\\", "/") for p in glob.glob(pattern.format(**sub), root_dir=root, recursive=True)
            ]
        return StageResult(artifacts=sorted(found), note=f"log: {log.name}")


class StubAdapter:
    """Estágio de mentira para demonstração e testes: grava um arquivo marcador e não consome nada."""

    def __call__(self, ctx: StageContext) -> StageResult:
        name = stage_key(ctx.spec.id, ctx.item).replace(":", "-")
        out = ctx.video_dir / "stubs" / f"{name}.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            f"{ctx.spec.title} ({ctx.spec.kind.value})\nfeedback: {ctx.feedback}\n", encoding="utf-8"
        )
        return StageResult(artifacts=[str(out.relative_to(ctx.video_dir))], note="stub")


def stub_registry() -> Registry:
    """Todos os estágios com adaptador de mentira: percorre o grafo inteiro sem custo."""
    from .stages import STAGES

    stub = StubAdapter()
    return {s.id: stub for s in STAGES}


def legacy_registry(project_dir: Path, render_tmp: str | None = None) -> Registry:
    """Estágios determinísticos ligados aos scripts do pipeline original (pasta privada, fora deste repositório).

    Estágios de agente e os passos manuais ficam sem adaptador até a Fase 3: o grafo para e pede ao humano.
    """
    py = project_dir / ".venv" / "Scripts" / "python.exe"
    python = str(py if py.exists() else Path(sys.executable))
    tools = project_dir / "tools"

    def script(name: str) -> list[str]:
        return [python, str(tools / name), "videos/{slug}"]

    render_env = {"TMP": render_tmp, "TEMP": render_tmp} if render_tmp else {}  # frames temporários grandes
    return {
        "narracao": SubprocessAdapter(
            [script("narracao.py")], project_dir, ["videos/{slug}/capitulos/*/audio/narracao.wav"]
        ),
        "narracao_qa": SubprocessAdapter(
            [script("limpar_estouros.py"), script("revisar_cortes.py"), script("enxugar_narracao.py")],
            project_dir,
            ["videos/{slug}/revisao_audio/finais.wav"],
        ),
        "trilha": SubprocessAdapter(
            [script("trilha_auto.py")], project_dir, ["videos/{slug}/musica/cap*.mp3"]
        ),
        "render": SubprocessAdapter(
            [["npx", "hyperframes", "render", "-o", "../{item}.mp4", "--fps", "30"]],
            str(project_dir / "videos" / "{slug}" / "capitulos" / "{item}" / "composicao"),
            ["capitulos/{item}/{item}.mp4"],
            env=render_env,
            artifact_root=str(project_dir / "videos" / "{slug}"),
        ),
        "final": SubprocessAdapter([script("finalizar.py")], project_dir, ["videos/{slug}/final/*.mp4"]),
    }
