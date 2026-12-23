"""Interface de uso do grafo: criar uma execução, rodar até o próximo portão, aprovar ou rejeitar, retomar."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import Command

from .adapters import Registry
from .graph import build_graph
from .stages import topological_order
from .state import Status, VideoState


@dataclass
class Outcome:
    kind: str  # "gate" | "finished" | "failed"
    gate: dict[str, Any] | None = None
    failed: str | None = None


SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def run_dir_for(runs_dir: Path | str, slug: str) -> Path:
    """Pasta da execução. O slug vira nome de pasta e de checkpoint: só letras, dígitos, `_` e `-`."""
    if not SLUG.fullmatch(slug):
        raise ValueError(f"slug inválido {slug!r}: use letras, dígitos, '_' e '-' (até 64 caracteres)")
    base = Path(runs_dir).resolve()
    run_dir = (base / slug).resolve()
    if run_dir.parent != base:
        raise ValueError(f"slug {slug!r} sai da pasta de execuções")
    return run_dir


class Runner:
    def __init__(self, run_dir: Path, registry: Registry):
        self.run_dir = run_dir
        self.registry = registry
        self._conn = sqlite3.connect(run_dir / "graph.sqlite", check_same_thread=False)
        self.graph = build_graph(run_dir, registry, SqliteSaver(self._conn))
        self.config = {"configurable": {"thread_id": VideoState.load(run_dir / "state.yaml").slug}}

    def close(self) -> None:
        self._conn.close()

    # --- criação -----------------------------------------------------------------
    @staticmethod
    def init(runs_dir: Path, slug: str, tema: str, chapters: list[str], **extra: Any) -> Path:
        run_dir = run_dir_for(runs_dir, slug)
        if (run_dir / "state.yaml").exists():
            raise FileExistsError(f"execução já existe: {run_dir}")
        run_dir.mkdir(parents=True)
        state = VideoState.new(slug, tema, topological_order(), chapters=chapters, **extra)
        state.save(run_dir / "state.yaml")
        return run_dir

    # --- execução ----------------------------------------------------------------
    def state(self) -> VideoState:
        return VideoState.load(self.run_dir / "state.yaml")

    def pending_gate(self) -> dict[str, Any] | None:
        snap = self.graph.get_state(self.config)
        for task in snap.tasks:
            if task.interrupts:
                return task.interrupts[0].value
        return None

    def _outcome(self) -> Outcome:
        gate = self.pending_gate()
        if gate:
            return Outcome("gate", gate=gate)
        st = self.state()
        failed = [s for s in st.order if st.status_of(s) == Status.FAILED]
        if failed:
            return Outcome("failed", failed=f"{failed[0]}: {self._failure_note(st, failed[0])}")
        return Outcome("finished")

    @staticmethod
    def _failure_note(st: VideoState, stage: str) -> str:
        rec = st.stages[stage]
        for item in rec.items.values():
            if item.status == Status.FAILED:
                return item.note
        return rec.note

    def run(self) -> Outcome:
        """Roda até o próximo portão, o fim ou uma falha. Se já há portão pendente, só o reporta."""
        if self.pending_gate() is None:
            self.graph.invoke({"slug": self.state().slug}, self.config)
        return self._outcome()

    def decide(self, approve: bool, note: str = "") -> Outcome:
        if self.pending_gate() is None:
            raise RuntimeError("não há portão pendente")
        self.graph.invoke(Command(resume={"approve": approve, "note": note}), self.config)
        return self._outcome()
