"""Especificação declarativa de cenas: o LLM descreve, o código valida e compila.

Cada cena e cada elemento é ancorado numa FRASE da narração (1–4 palavras); o tempo vem do `timing.json`
(palavra por palavra). Assim o elemento aparece no instante em que a palavra é dita, sem segundos escritos à mão.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .layout import frame_problems, place
from .numeros import fact_values
from .validators import Issue, parse_facts

SLUG = r"^[a-z0-9][a-z0-9-]{0,39}$"
Emphasis = Literal["none", "accent", "alert"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Beat(Strict):
    at: str = Field(min_length=1, description="frase de 1–4 palavras ditas na narração")
    kind: Literal["text", "number", "stamp", "sticker", "icon"]
    text: str = ""
    asset: str = ""  # sticker: id no manifesto; icon: nome do ícone embutido
    emphasis: Emphasis = "none"


class Background(Strict):
    kind: Literal["solid", "photo", "illustration"]
    tone: Literal["noite", "papel", "terra", "vermelho"] = "noite"
    asset: str = ""


class Scene(Strict):
    id: str = Field(pattern=SLUG)
    starts_at: str = ""  # "" só na primeira cena
    background: Background
    camera: Literal["none", "zoom_in", "zoom_out", "pan_left", "pan_right"] = "zoom_in"
    beats: list[Beat] = Field(default_factory=list)
    caption: str = ""
    facts: list[str] = Field(default_factory=list)


class ChapterScenes(Strict):
    chapter: str
    scenes: list[Scene] = Field(min_length=1)


ICONS = ("bus", "key", "arrow", "coin", "calendar", "road")


# --- tempo ----------------------------------------------------------------------------------------------------


class Word(BaseModel):
    model_config = ConfigDict(extra="ignore")
    palavra: str
    inicio: float
    fim: float = 0.0


class Timing(BaseModel):
    model_config = ConfigDict(extra="ignore")
    duracao: float
    palavras: list[Word]

    def narration(self) -> str:
        return " ".join(w.palavra for w in self.palavras)


def load_timing(path: Path) -> Timing:
    return Timing.model_validate(json.loads(path.read_bytes().decode("utf-8-sig")))


def _norm(word: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFD", word.lower()) if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]", "", plain)


def find_anchor(timing: Timing, phrase: str, from_index: int = 0) -> int | None:
    """Índice da primeira palavra da primeira ocorrência da frase a partir de `from_index`."""
    target = [t for t in (_norm(w) for w in phrase.split()) if t]
    if not target:
        return None
    words = [_norm(w.palavra) for w in timing.palavras]
    for i in range(from_index, len(words) - len(target) + 1):
        if words[i : i + len(target)] == target:
            return i
    return None


# --- validação ------------------------------------------------------------------------------------------------


@dataclass
class SceneRules:
    min_scene: float = 1.5
    max_scene: float = 12.0
    max_beats: int = 6
    max_visuals: int = 2
    max_text_chars: int = 30
    max_text_only_run: int = 2
    max_anchor_words: int = 4


@dataclass
class Asset:
    id: str
    kind: str  # photo | illustration | sticker
    file: str
    credit: str = ""


@dataclass
class ResolvedBeat:
    beat: Beat
    t: float  # tempo absoluto no capítulo (s)


@dataclass
class ResolvedScene:
    scene: Scene
    start: float
    end: float
    beats: list[ResolvedBeat] = field(default_factory=list)

    @property
    def duration(self) -> float:
        return self.end - self.start


def parse_spec(text: str) -> ChapterScenes:
    """Extrai o JSON da resposta (aceita cercas ```json) e valida o schema."""
    m = re.search(r"<cenas>(.*?)</cenas>", text, re.DOTALL)
    raw = (m.group(1) if m else text).strip()
    raw = re.sub(r"(?:^```(?:json)?\s*)|(?:\s*```$)", "", raw)
    try:
        return ChapterScenes.model_validate_json(raw)
    except ValidationError as exc:
        details = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()[:8])
        raise ValueError(f"spec fora do schema: {details}") from exc


def resolve(spec: ChapterScenes, timing: Timing) -> tuple[list[ResolvedScene], list[Issue]]:
    issues: list[Issue] = []
    starts: list[tuple[int, Scene]] = []
    cursor = 0
    for n, sc in enumerate(spec.scenes):
        if n == 0:
            idx = 0 if not sc.starts_at else find_anchor(timing, sc.starts_at, 0)
            if sc.starts_at and idx != 0 and (idx is None or timing.palavras[idx].inicio > 0.5):
                issues.append(
                    Issue("cena-ordem", "a primeira cena deve começar no início da narração", where=sc.id)
                )
                idx = 0
        else:
            idx = find_anchor(timing, sc.starts_at, cursor + 1) if sc.starts_at else None
            if idx is None:
                issues.append(
                    Issue(
                        "ancora",
                        f"começo da cena não achado depois da cena anterior: '{sc.starts_at}'",
                        where=sc.id,
                    )
                )
                continue
        cursor = idx
        starts.append((idx, sc))

    out: list[ResolvedScene] = []
    for k, (idx, sc) in enumerate(starts):
        end_idx = starts[k + 1][0] if k + 1 < len(starts) else len(timing.palavras)
        start = 0.0 if k == 0 else timing.palavras[idx].inicio
        end = timing.palavras[end_idx].inicio if end_idx < len(timing.palavras) else timing.duracao
        rs = ResolvedScene(sc, start, end)
        bcur = idx
        for beat in sc.beats:
            j = find_anchor(timing, beat.at, bcur)
            if j is None or j >= end_idx:
                issues.append(
                    Issue(
                        "ancora",
                        f"'{beat.at}' não é dita dentro desta cena, na ordem dos elementos",
                        where=sc.id,
                    )
                )
                continue
            bcur = j
            rs.beats.append(ResolvedBeat(beat, timing.palavras[j].inicio))
        out.append(rs)
    return out, issues


def validate_scenes(
    spec: ChapterScenes,
    timing: Timing,
    fatos_md: str,
    assets: dict[str, Asset],
    rules: SceneRules | None = None,
) -> tuple[list[ResolvedScene], list[Issue]]:
    rules = rules or SceneRules()
    resolved, issues = resolve(spec, timing)
    known = fact_values("\n".join(parse_facts(fatos_md).values()))
    facts = parse_facts(fatos_md)
    ids = [s.id for s in spec.scenes]
    if len(set(ids)) != len(ids):
        issues.append(Issue("schema", "ids de cena repetidos"))

    text_only_run = 0
    for rs in resolved:
        sc, where = rs.scene, rs.scene.id
        if rs.duration < rules.min_scene:
            issues.append(
                Issue("duracao", f"cena de {rs.duration:.1f}s; mínimo {rules.min_scene}s", where=where)
            )
        if rs.duration > rules.max_scene:
            issues.append(
                Issue(
                    "duracao", f"cena de {rs.duration:.1f}s; máximo {rules.max_scene}s: divida", where=where
                )
            )
        if sc.camera == "none" and not sc.beats:
            issues.append(Issue("movimento", "cena parada: sem câmera e sem elementos", where=where))
        if len(sc.beats) > rules.max_beats:
            issues.append(Issue("beats", f"{len(sc.beats)} elementos; máximo {rules.max_beats}", where=where))
        if sum(b.kind in ("sticker", "icon") for b in sc.beats) > rules.max_visuals:
            issues.append(Issue("beats", f"mais de {rules.max_visuals} figuras na cena", where=where))
        for b in sc.beats:
            if len(b.at.split()) > rules.max_anchor_words:
                issues.append(
                    Issue(
                        "ancora",
                        f"âncora com mais de {rules.max_anchor_words} palavras: '{b.at}'",
                        where=where,
                    )
                )
            if b.kind in ("text", "number", "stamp"):
                if not b.text.strip():
                    issues.append(Issue("texto", f"elemento {b.kind} sem texto", where=where))
                elif len(b.text) > rules.max_text_chars:
                    issues.append(
                        Issue(
                            "texto",
                            f"'{b.text[:24]}…' tem {len(b.text)} caracteres; máximo {rules.max_text_chars}",
                            where=where,
                        )
                    )
                for tok in re.findall(r"\d[\d.]*\d|\d", b.text):
                    value = float(re.sub(r"\D", "", tok))
                    if value not in known and value > 10:
                        issues.append(
                            Issue(
                                "numero",
                                f"o número {tok} na tela não consta nos fatos confirmados",
                                where=where,
                            )
                        )
            elif b.kind == "icon" and b.asset not in ICONS:
                issues.append(
                    Issue("asset", f"ícone '{b.asset}' desconhecido; use {', '.join(ICONS)}", where=where)
                )
            elif b.kind == "sticker" and getattr(assets.get(b.asset), "kind", None) != "sticker":
                issues.append(
                    Issue("asset", f"figurinha '{b.asset}' não existe no manifesto de imagens", where=where)
                )
        bg = sc.background
        if bg.kind in ("photo", "illustration"):
            asset = assets.get(bg.asset)
            if asset is None or asset.kind != bg.kind:
                issues.append(
                    Issue(
                        "asset",
                        f"fundo {bg.kind} '{bg.asset}' não existe no manifesto como {bg.kind}",
                        where=where,
                    )
                )
            elif bg.kind == "photo" and not (sc.caption.strip() or asset.credit):
                issues.append(Issue("legenda", "foto real exige legenda com o crédito", where=where))
            elif bg.kind == "illustration" and not sc.caption.startswith("ILUSTRAÇÃO ·"):
                issues.append(
                    Issue("legenda", "imagem de IA exige a legenda começando em 'ILUSTRAÇÃO ·'", where=where)
                )
        for fid in sc.facts:
            if fid not in facts:
                issues.append(Issue("fatos", f"cita {fid}, que não existe em fatos.md", where=where))
        if not sc.facts:
            issues.append(Issue("fatos", "cena sem fato de apoio (facts)", severity="warning", where=where))
        for problem in frame_problems(place([(b.kind, b.text) for b in sc.beats])):
            issues.append(Issue("quadro", problem, where=where))

        has_picture = bg.kind != "solid" or any(b.kind in ("sticker", "icon") for b in sc.beats)
        text_only_run = 0 if has_picture else text_only_run + 1
        if text_only_run > rules.max_text_only_run:
            issues.append(
                Issue(
                    "variedade",
                    f"mais de {rules.max_text_only_run} cenas seguidas só com texto: acrescente foto, figurinha ou ícone",
                    where=where,
                )
            )
    return resolved, issues
