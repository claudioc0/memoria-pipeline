"""Estado de um vídeo: máquina de estados por estágio, com portões de aprovação humana.

Regras:
- estágio sem portão:  pending → running → done | failed;  failed → running (nova tentativa)
- estágio com portão:  running → awaiting_approval → approved | rejected;  rejected → running (com a nota)
- refazer um estágio concluído invalida os estágios seguintes (voltam a pending).
- estágio por capítulo guarda um registro por capítulo em `items`; o status do estágio é derivado deles.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class Status(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    REJECTED = "rejected"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


COMPLETED = {Status.DONE, Status.APPROVED, Status.SKIPPED}

TRANSITIONS: dict[Status, set[Status]] = {
    Status.PENDING: {Status.RUNNING, Status.SKIPPED},
    Status.RUNNING: {Status.DONE, Status.FAILED, Status.AWAITING_APPROVAL},
    Status.AWAITING_APPROVAL: {Status.APPROVED, Status.REJECTED},
    Status.REJECTED: {Status.RUNNING},
    Status.FAILED: {Status.RUNNING},
    Status.DONE: {Status.RUNNING},
    Status.APPROVED: {Status.RUNNING},
    Status.SKIPPED: {Status.RUNNING},
}


class InvalidTransition(ValueError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


class Cost(BaseModel):
    """Consumo de uma execução (somado por estágio e por vídeo)."""

    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    seconds: float = 0.0

    def add(self, other: Cost) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.usd += other.usd
        self.seconds += other.seconds


class ArtifactRef(BaseModel):
    """Arquivo produzido por um estágio, relativo à pasta do vídeo."""

    path: str
    sha256: str | None = None


class GateDecision(BaseModel):
    stage: str
    item: str | None = None
    decision: Status  # APPROVED | REJECTED
    note: str = ""
    at: datetime = Field(default_factory=_now)


class StageRecord(BaseModel):
    status: Status = Status.PENDING
    attempts: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    note: str = ""
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    cost: Cost = Field(default_factory=Cost)
    items: dict[str, StageRecord] = Field(default_factory=dict)  # capítulo → registro

    @property
    def effective_status(self) -> Status:
        if not self.items:
            return self.status
        sts = [i.effective_status for i in self.items.values()]
        if any(s == Status.FAILED for s in sts):
            return Status.FAILED
        if any(s == Status.REJECTED for s in sts):
            return Status.REJECTED
        if all(s in COMPLETED for s in sts):
            return Status.APPROVED if any(s == Status.APPROVED for s in sts) else Status.DONE
        if any(s == Status.AWAITING_APPROVAL for s in sts):
            return Status.AWAITING_APPROVAL
        if any(s in (Status.RUNNING, *COMPLETED) for s in sts):
            return Status.RUNNING
        return Status.PENDING

    def move(self, new: Status, note: str = "") -> None:
        if new not in TRANSITIONS[self.status]:
            raise InvalidTransition(f"{self.status.value} → {new.value}")
        if new == Status.RUNNING:
            self.attempts += 1
            self.started_at = _now()
            self.finished_at = None
        elif new in COMPLETED | {Status.FAILED, Status.AWAITING_APPROVAL, Status.REJECTED}:
            self.finished_at = _now()
        self.status = new
        if note:
            self.note = note


class VideoState(BaseModel):
    """Estado persistido de um vídeo (`state.yaml` na pasta da execução)."""

    slug: str
    tema: str
    titulo: str | None = None
    tese: str | None = None
    objeto_heroi: str | None = None
    voz: str = "Algenib"
    motor_voz: str = "gemini"
    climas: dict[int, str] = Field(default_factory=dict)
    chapters: list[str] = Field(default_factory=list)  # ids dos capítulos ("01", "02", ...)
    order: list[str] = Field(default_factory=list)  # ordem topológica dos estágios
    stages: dict[str, StageRecord] = Field(default_factory=dict)
    decisions: list[GateDecision] = Field(default_factory=list)

    @classmethod
    def new(cls, slug: str, tema: str, order: list[str], **extra: Any) -> VideoState:
        return cls(slug=slug, tema=tema, order=order, stages={s: StageRecord() for s in order}, **extra)

    # --- consulta -----------------------------------------------------------------
    def status_of(self, stage: str) -> Status:
        return self.stages[stage].effective_status

    def is_complete(self, stage: str) -> bool:
        return self.status_of(stage) in COMPLETED

    def total_cost(self) -> Cost:
        total = Cost()

        def walk(rec: StageRecord) -> None:
            total.add(rec.cost)
            for it in rec.items.values():
                walk(it)

        for rec in self.stages.values():
            walk(rec)
        return total

    def feedback_for(self, stage: str, item: str | None = None) -> list[str]:
        """Notas de rejeição a entregar ao agente na próxima tentativa."""
        return [
            d.note
            for d in self.decisions
            if d.stage == stage and d.item == item and d.decision == Status.REJECTED and d.note
        ]

    # --- ações --------------------------------------------------------------------
    def _rec(self, stage: str, item: str | None) -> StageRecord:
        rec = self.stages[stage]
        if item is None:
            return rec
        return rec.items.setdefault(item, StageRecord())

    def start(self, stage: str, item: str | None = None) -> None:
        rec = self._rec(stage, item)
        if rec.status in COMPLETED:
            self.invalidate_downstream(stage)
        rec.move(Status.RUNNING)

    def finish(
        self,
        stage: str,
        item: str | None = None,
        *,
        needs_approval: bool = False,
        artifacts: list[ArtifactRef] | None = None,
        cost: Cost | None = None,
        note: str = "",
    ) -> None:
        rec = self._rec(stage, item)
        rec.move(Status.AWAITING_APPROVAL if needs_approval else Status.DONE, note)
        if artifacts:
            rec.artifacts = artifacts
        if cost:
            rec.cost.add(cost)

    def fail(self, stage: str, item: str | None = None, note: str = "") -> None:
        self._rec(stage, item).move(Status.FAILED, note)

    def decide(self, stage: str, approve: bool, note: str = "", item: str | None = None) -> None:
        rec = self._rec(stage, item)
        new = Status.APPROVED if approve else Status.REJECTED
        rec.move(new, note)
        self.decisions.append(GateDecision(stage=stage, item=item, decision=new, note=note))

    def invalidate_downstream(self, stage: str) -> list[str]:
        """Volta a pending tudo que vem depois de `stage` e já tinha rodado."""
        reset = []
        for later in self.order[self.order.index(stage) + 1 :]:
            rec = self.stages[later]
            if rec.status != Status.PENDING or rec.items:
                self.stages[later] = StageRecord()
                reset.append(later)
        return reset

    # --- persistência -------------------------------------------------------------
    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            yaml.safe_dump(self.model_dump(mode="json"), allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    @classmethod
    def load(cls, path: Path) -> VideoState:
        return cls.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


StageRecord.model_rebuild()
