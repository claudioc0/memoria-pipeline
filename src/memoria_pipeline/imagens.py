"""Estágio `imagens`: lê `imagens/prompts.md`, gera cada imagem pelo `ImageProvider` e escreve `imagens/manifest.json`.

Formato de `prompts.md` (um bloco por imagem; os títulos `##` só organizam):

    ## Capítulo 01
    ### ia-garagem · illustration · 16:9
    Garagem de ônibus ao entardecer, estilo ilustração editorial, sem texto.

Regras: id único e seguro para nome de arquivo; `illustration` é gerada aqui; `sticker` é gerada sobre fundo verde e recortada
(`recorte.py`) para PNG transparente; prompt não pede texto, logotipo nem legenda (a IA erra letras).
O manifesto marca a origem (`ia`, modelo, hash do prompt). Retomada: o que já existe (mesmo modelo e prompt) não é gerado nem cobrado de novo; ids citados numa nota de
rejeição do portão são refeitos.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .adapters import Registry, StageContext, StageResult
from .images import ASPECTS, ImageBlocked, ImageError, ImageProvider, ImageRequest
from .recorte import CutoutError, cutout
from .state import Cost

BLOCK = re.compile(
    r"^###\s+(?P<id>[A-Za-z0-9][A-Za-z0-9_-]{0,63})\s*·\s*(?P<kind>\w+)\s*·\s*(?P<aspect>\d+:\d+)\s*$"
)
KINDS = ("illustration", "sticker")
TEXT_REQUEST = re.compile(
    r"(?<!sem )(?<!no )\b(logotipo|logo|letreiro|legenda|escrito|escrita|texto escrito)\b", re.IGNORECASE
)
DEFAULT_MAX_IMAGES = 40


@dataclass(frozen=True)
class PromptSpec:
    id: str
    kind: str
    aspect: str
    prompt: str
    chapter: int = 0  # 0 = bloco fora de um `## Capítulo N`


CHAPTER = re.compile(r"^##\s+Cap[ií]tulo\s+(\d+)", re.IGNORECASE)


def parse_prompts(text: str) -> tuple[list[PromptSpec], list[str]]:
    specs: list[PromptSpec] = []
    problems: list[str] = []
    current: dict | None = None
    chapter = 0

    def close() -> None:
        if current is None:
            return
        prompt = " ".join(current["lines"]).strip()
        where = current["id"]
        if not prompt:
            problems.append(f"{where}: prompt vazio")
        elif TEXT_REQUEST.search(prompt):
            problems.append(f"{where}: o prompt pede texto/logotipo (a IA erra letras); descreva sem texto")
        specs.append(
            PromptSpec(current["id"], current["kind"], current["aspect"], prompt, current["chapter"])
        )

    for line in text.splitlines():
        heading = CHAPTER.match(line)
        if heading:
            close()
            current, chapter = None, int(heading.group(1))
        elif line.startswith("### "):
            close()
            m = BLOCK.match(line.strip())
            if not m:
                problems.append(f"título de bloco inválido: {line.strip()!r} (use `### id · tipo · 16:9`)")
                current = None
                continue
            current = {**m.groupdict(), "lines": [], "chapter": chapter}
            if m["kind"] not in KINDS:
                problems.append(f"{m['id']}: tipo {m['kind']!r} inválido (use {' ou '.join(KINDS)})")
            if m["aspect"] not in ASPECTS:
                problems.append(f"{m['id']}: proporção {m['aspect']!r} não suportada")
        elif current is not None and not line.startswith("#"):
            current["lines"].append(line.strip())
    close()
    seen: set[str] = set()
    for s in specs:
        if s.id in seen:
            problems.append(f"id repetido: {s.id}")
        seen.add(s.id)
    return specs, problems


def _fingerprint(provider: ImageProvider, spec: PromptSpec) -> str:
    return hashlib.sha256(f"{provider.model}|{spec.aspect}|{spec.prompt}".encode()).hexdigest()[:16]


class ImagensAdapter:
    def __init__(self, provider: ImageProvider, max_images: int = DEFAULT_MAX_IMAGES):
        self.provider, self.max_images = provider, max_images

    def __call__(self, ctx: StageContext) -> StageResult:
        images = ctx.video_dir / "imagens"
        specs = self._load_specs(images)
        manifest_path = images / "manifest.json"
        rows = (
            {r["id"]: r for r in json.loads(manifest_path.read_text(encoding="utf-8"))}
            if manifest_path.exists()
            else {}
        )
        # ids citados numa nota de rejeição do portão são refeitos mesmo que o arquivo exista
        forced = {s.id for s in specs if any(s.id in note for note in ctx.feedback)}
        todo = [s for s in specs if s.id in forced or not self._done(images, rows.get(s.id), s)]
        if len(todo) > self.max_images:
            raise RuntimeError(
                f"{len(todo)} imagens a gerar passam do teto de {self.max_images}: "
                "revise os prompts ou aumente o teto de propósito"
            )
        cost, failures = Cost(), []
        for spec in todo:
            try:
                rows[spec.id] = self._make(images, spec, spec.id in forced, cost)
            except (ImageBlocked, CutoutError) as exc:  # uma recusa não perde as imagens boas já geradas
                failures.append(f"{spec.id}: {exc}")
                continue
            except ImageError as exc:
                self._save(manifest_path, rows)
                raise RuntimeError(f"{spec.id}: {exc}") from exc
            self._save(
                manifest_path, rows
            )  # a cada imagem: falha adiante não perde nem repete o que foi pago
        self._save(manifest_path, rows)
        if failures:
            raise RuntimeError("imagens que não saíram: " + "; ".join(failures))
        note = f"{len(todo)} imagem(ns) gerada(s) por {self.provider.name}"
        return StageResult(
            artifacts=["imagens/manifest.json"] + [f"imagens/{r['file']}" for r in rows.values()],
            cost=cost,
            note=note,
        )

    @staticmethod
    def _load_specs(images: Path) -> list[PromptSpec]:
        src = images / "prompts.md"
        if not src.is_file():
            raise RuntimeError("imagens/prompts.md não existe (estágio imagens_prompts)")
        specs, problems = parse_prompts(src.read_text(encoding="utf-8-sig"))
        if problems:
            raise RuntimeError("prompts de imagem com problemas: " + "; ".join(problems))
        return specs

    def _row(self, spec: PromptSpec, file: str, **extra) -> dict:
        return {
            "id": spec.id,
            "kind": spec.kind,
            "file": file,
            "credit": "",
            "origem": "ia",
            "modelo": self.provider.model,
            "prompt_sha256": _fingerprint(self.provider, spec),
            **extra,
        }

    def _make(self, images: Path, spec: PromptSpec, force: bool, cost: Cost) -> dict:
        if spec.kind == "illustration":
            result = self.provider.generate(ImageRequest(spec.prompt, spec.aspect))
            cost.add(result.cost)
            name = spec.id + result.extension
            (images / name).write_bytes(result.data)
            return self._row(spec, name)
        raw = self._raw(images, spec, force, cost)
        cut = cutout(
            raw.read_bytes()
        )  # CutoutError: o bruto fica guardado, a nova tentativa não gera de novo
        name = spec.id + ".png"
        (images / name).write_bytes(cut.png)
        return self._row(
            spec, name, recorte={"cor_fundo": list(cut.key), "transparente": round(cut.transparent, 3)}
        )

    def _raw(self, images: Path, spec: PromptSpec, force: bool, cost: Cost) -> Path:
        """Figurinha bruta (fundo verde). Reaproveita a já gerada com o mesmo prompt: recortar de novo não custa."""
        raw_dir = images / "brutas"
        raw_dir.mkdir(exist_ok=True)
        stamp = raw_dir / f"{spec.id}.sha"
        fp = _fingerprint(self.provider, spec)
        existing = [p for p in raw_dir.glob(f"{spec.id}.*") if p.suffix != ".sha"]
        if existing and not force and stamp.exists() and stamp.read_text(encoding="utf-8") == fp:
            return existing[0]
        for old in existing:
            old.unlink()
        result = self.provider.generate(ImageRequest(spec.prompt, spec.aspect))
        cost.add(result.cost)
        path = raw_dir / (spec.id + result.extension)
        path.write_bytes(result.data)
        stamp.write_text(fp, encoding="utf-8")
        return path

    def _done(self, images: Path, row: dict | None, spec: PromptSpec) -> bool:
        """Já gerada com este mesmo modelo, proporção e prompt (prompt editado = gerar de novo)."""
        return bool(
            row
            and row.get("origem") == "ia"
            and (images / row["file"]).is_file()
            and row.get("prompt_sha256") == _fingerprint(self.provider, spec)
        )

    @staticmethod
    def _save(path: Path, rows: dict) -> None:
        path.write_text(
            json.dumps(list(rows.values()), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )


def images_registry(provider: ImageProvider | None) -> Registry:
    return {"imagens": ImagensAdapter(provider)} if provider else {}
