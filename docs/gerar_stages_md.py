"""Gera docs/stages.md a partir de stages.py (a fonte da verdade). Uso: python docs/gerar_stages_md.py"""

from collections import Counter
from pathlib import Path

from memoria_pipeline import STAGES, Kind

KIND = {
    Kind.AGENT: "agente",
    Kind.DETERMINISTIC: "código",
    Kind.PROVIDER: "provedor",
    Kind.EXTERNAL: "manual hoje",
    Kind.HUMAN: "humano",
}
c = Counter(s.kind for s in STAGES)
out = [
    "# Estágios",
    "",
    "Gerado por `docs/gerar_stages_md.py` a partir de [`stages.py`](../src/memoria_pipeline/stages.py).",
    "",
    f"{len(STAGES)} estágios: " + ", ".join(f"{c[k]} {KIND[k]}" for k in Kind if c[k]) + ".",
    "",
    "```mermaid",
    "flowchart LR",
]
for s in STAGES:
    shape = ("{{", "}}") if s.gate else ("[", "]")
    out.append(f'  {s.id}{shape[0]}"{s.title}"{shape[1]}')
for s in STAGES:
    for n in s.needs:
        out.append(f"  {n} --> {s.id}")
out += [
    "```",
    "",
    "Losango duplo = termina em portão de aprovação humana.",
    "",
    "| Estágio | Tipo | Portão | Por capítulo | Fase | Substitui (scripts originais) | Validadores |",
    "|---|---|---|---|---|---|---|",
]
for s in STAGES:
    out.append(
        f"| `{s.id}` | {KIND[s.kind]} | {'sim' if s.gate else ''} | {'sim' if s.per_chapter else ''} | {s.phase} | "
        f"{', '.join(f'`{x}`' for x in s.legacy)} | {'; '.join(s.validators)} |"
    )
out += ["", "## Notas", ""] + [f"- **{s.id}**: {s.note}" for s in STAGES if s.note]
Path(__file__).with_name("stages.md").write_text("\n".join(out) + "\n", encoding="utf-8")
