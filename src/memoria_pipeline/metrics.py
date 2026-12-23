"""Métricas por execução, calculadas só de artefatos que o pipeline já grava (state.yaml, *.validacao.json).

Duas perguntas: o agente acerta sem ajuda do código? (tentativas até passar nos validadores) e o humano aceita
o que sai? (portões aprovados de primeira, rejeições). Mais custo e tempo. Nada é estimado: execução sem
dados dá campo vazio, não zero inventado.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .state import Status, VideoState


@dataclass
class VideoMetrics:
    slug: str
    usd: float = 0.0
    seconds: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    gates: int = 0  # portões que receberam ao menos uma decisão
    first_pass: int = 0  # ... e foram aprovados na primeira
    rejections: int = 0
    failures: int = 0  # estágios em `failed`
    agent_runs: int = 0  # relatórios de validação encontrados
    agent_first_try: int = 0  # ... que passaram na 1ª tentativa
    agent_attempts: int = 0
    by_stage: dict[str, dict] = field(default_factory=dict)

    @property
    def first_pass_rate(self) -> float | None:
        return self.first_pass / self.gates if self.gates else None

    @property
    def agent_first_try_rate(self) -> float | None:
        return self.agent_first_try / self.agent_runs if self.agent_runs else None


def _walk(rec, stage: str, out: dict[str, dict]):
    row = out.setdefault(stage, {"usd": 0.0, "seconds": 0.0, "tentativas": 0})
    row["usd"] += rec.cost.usd
    row["seconds"] += rec.cost.seconds
    row["tentativas"] += rec.attempts
    for it in rec.items.values():
        _walk(it, stage, out)


def _failed(rec) -> int:
    return int(rec.status == Status.FAILED) + sum(_failed(i) for i in rec.items.values())


def agent_attempts(run_dir: Path) -> list[int]:
    """Número de tentativas de cada relatório `*.validacao.json` (formato `{"tentativas": [...]}`)."""
    counts = []
    for f in sorted(run_dir.rglob("*.validacao.json")):
        try:
            data = json.loads(f.read_bytes().decode("utf-8-sig"))
        except ValueError:
            continue
        tries = data.get("tentativas") if isinstance(data, dict) else None
        if isinstance(tries, list) and tries:
            counts.append(len(tries))
    return counts


def video_metrics(run_dir: Path) -> VideoMetrics:
    st = VideoState.load(run_dir / "state.yaml")
    m = VideoMetrics(st.slug)
    total = st.total_cost()
    m.usd, m.seconds = total.usd, total.seconds
    m.input_tokens, m.output_tokens = total.input_tokens, total.output_tokens
    for stage, rec in st.stages.items():
        _walk(rec, stage, m.by_stage)
        m.failures += _failed(rec)
    by_gate: dict[tuple[str, str | None], list[Status]] = {}
    for d in st.decisions:
        by_gate.setdefault((d.stage, d.item), []).append(d.decision)
    for decisions in by_gate.values():
        m.gates += 1
        m.first_pass += decisions[0] == Status.APPROVED
        m.rejections += sum(1 for d in decisions if d == Status.REJECTED)
    counts = agent_attempts(run_dir)
    m.agent_runs, m.agent_attempts = len(counts), sum(counts)
    m.agent_first_try = sum(1 for c in counts if c == 1)
    return m


def _pct(x: float | None) -> str:
    return "—" if x is None else f"{x:.0%}"


def report_markdown(items: list[VideoMetrics]) -> str:
    lines = [
        "| vídeo | custo US$ | tempo | portões de 1ª | rejeições | agente de 1ª | falhas |",
        "|---|---|---|---|---|---|---|",
    ]
    for m in items:
        gates = f"{m.first_pass}/{m.gates} ({_pct(m.first_pass_rate)})" if m.gates else "—"
        agent = (
            f"{m.agent_first_try}/{m.agent_runs} ({_pct(m.agent_first_try_rate)})" if m.agent_runs else "—"
        )
        lines.append(
            f"| {m.slug} | {m.usd:.2f} | {m.seconds:.0f}s | {gates} | {m.rejections} | {agent} | {m.failures} |"
        )
    if len(items) > 1:
        g, fp = sum(m.gates for m in items), sum(m.first_pass for m in items)
        ar, af = sum(m.agent_runs for m in items), sum(m.agent_first_try for m in items)
        lines.append(
            f"| **total ({len(items)})** | {sum(m.usd for m in items):.2f} | {sum(m.seconds for m in items):.0f}s "
            f"| {fp}/{g} ({_pct(fp / g if g else None)}) | {sum(m.rejections for m in items)} "
            f"| {af}/{ar} ({_pct(af / ar if ar else None)}) | {sum(m.failures for m in items)} |"
        )
    return "\n".join(lines)
