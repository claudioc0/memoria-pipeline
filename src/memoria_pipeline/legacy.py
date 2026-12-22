"""Importa os `video.yaml` do pipeline original (texto livre misturado ao status) para o `VideoState` novo.

Os arquivos antigos foram escritos à mão: comentários e frases soltas no valor do status, dois-pontos sem aspas
(quebram o YAML), caracteres de controle. O importador repara o texto, lê o que der e normaliza o status para o
enum novo, guardando a frase original como nota.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from .stages import topological_order
from .state import StageRecord, Status, VideoState

# nome da etapa no formato antigo → estágios novos que ela cobre
STAGE_MAP: dict[str, tuple[str, ...]] = {
    "pesquisa": ("dossie", "fatos"),
    "roteiro": ("roteiro",),
    "narracao": ("narracao", "narracao_qa"),
    "imagens": ("imagens_prompts", "imagens"),
    "musica": ("trilha",),
    "montagem": ("cenas", "montagem", "critico", "capitulo_gate"),
    "render": ("render",),
    "final": ("final",),
}

_KEYWORDS: list[tuple[re.Pattern[str], Status]] = [
    (re.compile(r"^\s*pendente\b", re.IGNORECASE), Status.PENDING),
    (re.compile(r"^\s*(aguard|falta)", re.IGNORECASE), Status.AWAITING_APPROVAL),
    (re.compile(r"^\s*(em andamento|gerando|parcial)\b", re.IGNORECASE), Status.RUNNING),
    (re.compile(r"^\s*aprovad", re.IGNORECASE), Status.APPROVED),
    (
        re.compile(r"^\s*(feito|pronto|gerada|gravada|aplicada|publicado|escrito)\b", re.IGNORECASE),
        Status.DONE,
    ),
]
_DONE_HINT = re.compile(
    r"\b(pront[oa]s?|aprovad[oa]s?|renderizad[oa]s?|montad[oa]s?|feito|gerad[oa]s?)\b", re.IGNORECASE
)

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_STRUCTURAL = re.compile(r"^\s*(#|-\s|[\w\-]+:)")
_KEYLINE = re.compile(r"^(\s*)([\w\-]+):[ \t]+(?![\"'\[{|>&*!%@`])(.*)$")


def repair_yaml(text: str) -> str:
    """Remove caracteres de controle e põe aspas em valores com ': ' no meio (sem tocar nos comentários)."""
    out: list[str] = []
    for line in _CONTROL.sub("", text).splitlines():
        if line.strip() and not _STRUCTURAL.match(line):
            out.append("# (linha sem chave, ignorada) " + line.strip())  # texto órfão de arquivo corrompido
            continue
        m = _KEYLINE.match(line)
        if m:
            indent, key, rest = m.groups()
            value, sep, comment = rest.partition("  #")
            if ": " in value or value.rstrip().endswith(":") or " #" in value:
                value = '"' + value.strip().replace("\\", "\\\\").replace('"', '\\"') + '"'
                line = f"{indent}{key}: {value}{sep}{comment}"
        out.append(line)
    return "\n".join(out)


def normalize_status(raw: Any) -> tuple[Status, str]:
    """Texto livre do status antigo → (Status, nota)."""
    if isinstance(raw, bool) or raw is None:
        return Status.PENDING, ""
    if isinstance(raw, dict):  # ex.: shorts: {01: feito, 02: feito}
        parts = [normalize_status(v)[0] for v in raw.values()]
        if parts and all(p in (Status.DONE, Status.APPROVED) for p in parts):
            return Status.DONE, ""
        return (Status.RUNNING if parts else Status.PENDING), ""
    text = str(raw).strip()
    for pat, st in _KEYWORDS:
        if pat.search(text):
            return st, text if len(text) > 12 else ""
    if _DONE_HINT.search(text):
        return Status.DONE, text
    return Status.RUNNING, text


_STATUS_COMMENT = re.compile(r"^\s+([\w\-]+):[^#\n]*?\s+#\s*(.+)$")


def status_comments(text: str) -> dict[str, str]:
    """Comentário no fim de cada linha do bloco `status:` (o YAML o descarta, mas é onde o autor anotava o estado)."""
    out: dict[str, str] = {}
    in_block = False
    for line in text.splitlines():
        if re.match(r"^status:\s*$", line):
            in_block = True
            continue
        if in_block and line and not line.startswith((" ", "\t")):
            in_block = False
        if in_block and (m := _STATUS_COMMENT.match(line)):
            out[m.group(1)] = m.group(2).strip()
    return out


def load_legacy_yaml(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        data = yaml.safe_load(repair_yaml(text))
    if not isinstance(data, dict):
        raise TypeError(f"{path}: não é um mapeamento YAML")
    return data


def import_video_yaml(path: Path) -> VideoState:
    data = load_legacy_yaml(path)
    order = topological_order()
    state = VideoState.new(
        slug=str(data.get("slug") or path.parent.name),
        tema=str(data.get("tema") or ""),
        order=order,
        titulo=(str(data["titulo"]) if data.get("titulo") else None),
        tese=(str(data["tese"]) if data.get("tese") else None),
        objeto_heroi=(str(data["objeto_heroi"]) if data.get("objeto_heroi") else None),
        voz=str(data.get("voz") or "Algenib"),
        motor_voz=str(data.get("motor_voz") or "gemini"),
        climas={int(k): str(v) for k, v in (data.get("climas") or {}).items() if str(k).isdigit()},
    )
    comments = status_comments(path.read_text(encoding="utf-8"))
    for old, raw in (data.get("status") or {}).items():
        status, note = normalize_status(raw)
        note = note or comments.get(str(old), "")
        for new in STAGE_MAP.get(str(old), ()):
            rec: StageRecord = state.stages[new]
            rec.status = status
            rec.note = note
    return state
