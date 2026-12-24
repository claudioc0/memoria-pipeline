"""Grafo LangGraph da produção de um vídeo.

- O plano de execução expande os estágios por capítulo em ordem "capítulo a capítulo" (como o humano revisa).
- Cada nó é um (estágio, capítulo): roda o adaptador, grava o estado em `state.yaml` e, se houver portão, pausa com
  `interrupt()`. No máximo um `interrupt` por nó, então a retomada nunca confunde decisões.
- `state.yaml` é a verdade do domínio (auditável, legível); o checkpointer do LangGraph guarda só a posição no grafo.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from .adapters import Registry, StageContext, StageResult
from .events import EventLog
from .stages import BY_ID, STAGES, StageSpec, topological_order
from .state import COMPLETED, ArtifactRef, Cost, Status, VideoState

Node = tuple[str, str | None]  # (estágio, capítulo | None)


class GraphState(TypedDict, total=False):
    slug: str


def execution_plan(chapters: list[str], order: list[str] | None = None) -> list[Node]:
    """Ordem de execução. Estágios por capítulo consecutivos formam um bloco percorrido capítulo a capítulo."""
    order = order or topological_order()
    plan: list[Node] = []
    i = 0
    while i < len(order):
        spec = BY_ID[order[i]]
        if not spec.per_chapter:
            plan.append((spec.id, None))
            i += 1
            continue
        block = []
        while i < len(order) and BY_ID[order[i]].per_chapter:
            block.append(order[i])
            i += 1
        for ch in chapters:
            plan.extend((s, ch) for s in block)
    return plan


def check_plan(plan: list[Node]) -> None:
    """Toda dependência de um nó aparece antes dele no plano."""
    seen: set[Node] = set()
    for stage, item in plan:
        for need in BY_ID[stage].needs:
            deps = [n for n in plan if n[0] == need and (item is None or n[1] in (None, item))]
            missing = [d for d in deps if d not in seen]
            if missing:
                raise ValueError(f"{stage}:{item} roda antes de {missing}")
        seen.add((stage, item))


def _manual_payload(spec: StageSpec, item: str | None, kind: str) -> dict[str, Any]:
    return {
        "stage": spec.id,
        "item": item,
        "title": spec.title,
        "kind": spec.kind.value,
        "gate": kind,
        "writes": list(spec.writes),
        "note": spec.note,
    }


def build_graph(
    run_dir: Path,
    registry: Registry,
    checkpointer: BaseCheckpointSaver | None = None,
):
    state_path = run_dir / "state.yaml"
    video_dir = run_dir / "video"
    events = EventLog(run_dir / "events.jsonl")
    chapters = VideoState.load(state_path).chapters
    plan = execution_plan(chapters)
    check_plan(plan)

    def make_node(stage: str, item: str | None):
        spec = BY_ID[stage]
        key = stage if item is None else f"{stage}@{item}"  # ":" é reservado pelo LangGraph

        def node(_: GraphState) -> GraphState:
            st = VideoState.load(state_path)
            rec = (
                st.stages[stage]
                if item is None
                else st.stages[stage].items.setdefault(item, type(st.stages[stage])())
            )
            if rec.status in COMPLETED:
                return {}
            adapter = registry.get(stage)
            if rec.status != Status.AWAITING_APPROVAL:  # retomada num portão pendente não refaz o trabalho
                st.start(stage, item)
                st.save(state_path)
                events.emit("stage_started", stage=stage, item=item, attempt=_rec(st, stage, item).attempts)
                t0 = time.monotonic()
                try:
                    if adapter is None:
                        result = StageResult(note="passo manual")
                    else:
                        ctx = StageContext(spec, item, st.slug, video_dir, st.feedback_for(stage, item), st)
                        result = adapter(ctx)
                except Exception as exc:  # noqa: BLE001 - qualquer falha de adaptador vira estado "failed"
                    st.fail(stage, item, f"{type(exc).__name__}: {exc}")
                    st.save(state_path)
                    events.emit("stage_failed", stage=stage, item=item, error=str(exc))
                    return {}
                cost = result.cost or Cost()
                cost.seconds = time.monotonic() - t0  # tempo do estágio; já inclui o das chamadas ao modelo
                gate = spec.gate or adapter is None
                st.finish(
                    stage,
                    item,
                    needs_approval=gate,
                    cost=cost,
                    note=result.note,
                    artifacts=[ArtifactRef(path=p) for p in result.artifacts],
                )
                st.save(state_path)
                events.emit(
                    "stage_finished",
                    stage=stage,
                    item=item,
                    gate=gate,
                    artifacts=result.artifacts,
                    seconds=round(cost.seconds, 3),
                    usd=cost.usd,
                )
                if not gate:
                    return {}
            payload = _manual_payload(spec, item, "manual" if adapter is None else "approval")
            payload["artifacts"] = [a.path for a in _rec(st, stage, item).artifacts]
            payload["note_atual"] = _rec(st, stage, item).note
            decision = interrupt(payload)  # pausa até alguém aprovar ou rejeitar
            st = VideoState.load(state_path)
            approve = bool(decision.get("approve"))
            st.decide(stage, approve, decision.get("note", ""), item)
            st.save(state_path)
            events.emit(
                "gate_decision", stage=stage, item=item, approve=approve, note=decision.get("note", "")
            )
            return {}

        return key, node

    def route(nodes: list[str], idx: int):
        def after(_: GraphState) -> str:
            st = VideoState.load(state_path)
            stage, item = plan[idx]
            status = _rec(st, stage, item).status
            if status == Status.REJECTED:
                return nodes[idx]  # refaz com a nota de rejeição
            if status in COMPLETED:
                return nodes[idx + 1] if idx + 1 < len(nodes) else END
            return END  # failed

        return after

    g = StateGraph(GraphState)
    names = []
    for stage, item in plan:
        name, fn = make_node(stage, item)
        g.add_node(name, fn)
        names.append(name)
    g.add_edge(START, names[0])
    for i, name in enumerate(names):
        targets = {name: name, END: END}
        if i + 1 < len(names):
            targets[names[i + 1]] = names[i + 1]
        g.add_conditional_edges(name, route(names, i), targets)
    return g.compile(checkpointer=checkpointer)


def _rec(st: VideoState, stage: str, item: str | None):
    return st.stages[stage] if item is None else st.stages[stage].items[item]


__all__ = ["STAGES", "build_graph", "check_plan", "execution_plan"]
