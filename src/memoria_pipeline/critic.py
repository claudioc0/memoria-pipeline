"""Crítico visual: renderiza quadros de cada cena, checa o que dá por código e pede um parecer ao modelo.

Camadas, da mais barata para a mais cara:
1. spec (sem render): buracos — trechos longos de fundo sólido sem nenhum elemento na tela;
2. quadros (render de verdade, via `hyperframes snapshot --elements`): quadro vazio, elemento fora do quadro;
3. modelo com visão: lê os quadros e devolve problemas estruturados.
Só as camadas 1–2 podem reprovar sozinhas; o modelo acrescenta nuances, nunca é a única barreira.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from importlib import resources
from itertools import pairwise
from pathlib import Path

from .compiler import HYPERFRAMES
from .llm import LLMProvider, LLMRequest
from .scenes import ChapterScenes, ResolvedScene
from .state import Cost
from .validators import Issue


@dataclass
class Frame:
    path: Path
    time: float
    elements: list[dict] = field(default_factory=list)


Snapshotter = Callable[[Path, list[float], Path], list[Frame]]


def snapshot_frames(project: Path, times: list[float], out_dir: Path) -> list[Frame]:
    """Renderiza os instantes pedidos (`--describe false`: nunca gasta chave do Gemini)."""
    npx = shutil.which("npx")
    if npx is None:
        raise RuntimeError("npx não encontrado no PATH (instale o Node.js)")
    env = dict(os.environ)
    if tmp := os.environ.get("MEMORIA_RENDER_TMP"):
        env.update(TMP=tmp, TEMP=tmp)
    out_dir.mkdir(parents=True, exist_ok=True)
    elements = out_dir / "elementos.json"
    cmd = [
        npx, "--yes", HYPERFRAMES, "snapshot",
        "--at", ",".join(f"{t:.2f}" for t in times),
        "--no-end", "--describe", "false",
        "--elements", str(elements), "-o", str(out_dir),
    ]  # fmt: skip
    proc = subprocess.run(
        cmd, cwd=project, env=env, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=900, check=False,
    )  # fmt: skip
    if proc.returncode != 0 or not elements.exists():
        raise RuntimeError(f"hyperframes snapshot falhou:\n{(proc.stdout + proc.stderr)[-2000:]}")
    data = json.loads(elements.read_bytes().decode("utf-8-sig"))
    return [Frame(Path(f["path"]), float(f["time"]), f.get("elements", [])) for f in data["frames"]]


def plan_times(scenes: list[ResolvedScene]) -> list[tuple[str, float, float]]:
    """Por cena: (id, instante logo após o início, instante com todos os elementos já visíveis)."""
    plan = []
    for rs in scenes:
        early = min(rs.start + 0.3, rs.end - 0.05)
        last_beat = max((b.t for b in rs.beats), default=rs.start)
        full = min(max(last_beat + 1.0, early + 0.3), rs.end - 0.05)
        plan.append((rs.scene.id, round(early, 2), round(full, 2)))
    return plan


def gap_issues(scenes: list[ResolvedScene], max_gap: float = 6.0) -> list[Issue]:
    """Fundo sólido sem elemento novo por muito tempo = tela parada. Foto/ilustração de fundo contam como imagem."""
    out = []
    for rs in scenes:
        if rs.scene.background.kind != "solid":
            continue
        marks = [rs.start] + sorted(b.t for b in rs.beats) + [rs.end]
        worst = max(b - a for a, b in pairwise(marks))
        if worst > max_gap:
            out.append(
                Issue(
                    "buraco",
                    f"cena {rs.scene.id}: {worst:.1f}s de fundo sólido sem elemento novo; adicione elementos ancorados na narração",
                    "error" if worst > 2 * max_gap else "warning",
                    rs.scene.id,
                )
            )
    return out


def frame_issues(scene_id: str, frame: Frame, solid_bg: bool) -> list[Issue]:
    visible = [e for e in frame.elements if e.get("kind") in ("text", "media")]
    out = []
    if solid_bg and not visible:
        out.append(
            Issue("quadro-vazio", f"cena {scene_id} em {frame.time:.1f}s: nada na tela", "error", scene_id)
        )
    for e in visible:
        x0, y0, x1, y1 = e.get("box", [0, 0, 0, 0])
        if x0 < -0.01 or y0 < -0.01 or x1 > 1.01 or y1 > 1.01:
            out.append(
                Issue(
                    "fora-do-quadro",
                    f"cena {scene_id} em {frame.time:.1f}s: elemento {e.get('label') or e.get('selector')} sai do quadro",
                    "error",
                    scene_id,
                )
            )
    return out


@dataclass
class Review:
    approved: bool
    issues: list[Issue]
    notes: list[Issue]  # avisos: registrados, não reprovam
    frames: list[Frame]
    cost: Cost = field(default_factory=Cost)


def parse_critique(text: str) -> tuple[bool, list[dict]]:
    m = re.search(r"<critica>(.*?)</critica>", text, re.DOTALL)
    raw = (m.group(1) if m else text).strip()
    raw = re.sub(r"(?:^```(?:json)?\s*)|(?:\s*```$)", "", raw)
    try:
        data = json.loads(raw)
        problems = data.get("problemas", [])
        if not isinstance(problems, list):
            raise TypeError
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValueError(f"resposta do crítico não é JSON válido: {exc}") from exc
    return bool(data.get("aprovado", False)), [p for p in problems if isinstance(p, dict)]


def system_prompt() -> str:
    return (
        resources.files("memoria_pipeline").joinpath("prompts/critico_system.md").read_text(encoding="utf-8")
    )


class VisualCritic:
    def __init__(self, provider: LLMProvider | None, snapshot: Snapshotter = snapshot_frames):
        self.provider, self.snapshot = provider, snapshot

    def review(
        self,
        project: Path,
        spec: ChapterScenes,
        scenes: list[ResolvedScene],
        out_dir: Path,
        images_note: str = "",
    ) -> Review:
        issues = gap_issues(scenes)
        plan = plan_times(scenes)
        times = sorted({t for _, a, b in plan for t in (a, b)})
        frames = self.snapshot(project, times, out_dir)
        by_time = {round(f.time, 2): f for f in frames}
        solid = {rs.scene.id: rs.scene.background.kind == "solid" for rs in scenes}
        finals: list[tuple[str, Frame]] = []
        for sid, early, full in plan:
            for t in (early, full):
                if (f := by_time.get(t)) is not None:
                    issues += frame_issues(sid, f, solid[sid])
            if (f := by_time.get(full)) is not None:
                finals.append((sid, f))
        cost, notes = Cost(), []
        if self.provider is not None and finals:
            by_id = {rs.scene.id: rs for rs in scenes}
            lines = []
            for n, (sid, f) in enumerate(finals, 1):
                rs = by_id[sid]
                beats = (
                    "; ".join(f"{b.beat.kind}:{b.beat.text or b.beat.asset}" for b in rs.beats)
                    or "(sem elementos)"
                )
                lines.append(
                    f"Imagem {n} = cena {sid} em {f.time:.1f}s · fundo {rs.scene.background.kind}/"
                    f"{rs.scene.background.tone or rs.scene.background.asset} · câmera {rs.scene.camera} · elementos: {beats}"
                )
            user = "\n".join(lines) + (f"\n\nImagens disponíveis: {images_note}" if images_note else "")
            resp = self.provider.complete(
                LLMRequest(system_prompt(), user, max_tokens=8000, images=tuple(f.path for _, f in finals))
            )
            cost.add(resp.cost())
            _, problems = parse_critique(resp.text)
            for p in problems:
                sev = "error" if p.get("gravidade") == "erro" else "warning"
                msg = f"cena {p.get('cena', '?')}: {p.get('problema', '')} → {p.get('correcao', '')}"
                (issues if sev == "error" else notes).append(
                    Issue("visual", msg, sev, str(p.get("cena", "")))
                )
        errors = [i for i in issues if i.severity == "error"]
        notes += [i for i in issues if i.severity != "error"]
        return Review(not errors, errors, notes, frames, cost)
