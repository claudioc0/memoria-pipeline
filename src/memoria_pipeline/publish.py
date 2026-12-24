"""Estágios de publicação: `publicacao` (pacote + autorização humana) e `youtube` (envio privado ou simulação).

O pacote é validado antes do portão, então a pessoa aprova algo que já passou nas regras do YouTube. O envio só
acontece depois da aprovação, é sempre privado e, sem `live` e credenciais, apenas grava o que enviaria.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .adapters import Registry, StageContext, StageResult
from .youtube import QUOTA, Credentials, YouTubeClient, YouTubeError, build_package

OUT_DIR = "publicacao"


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _state_title(ctx: StageContext) -> str | None:
    return ctx.state.titulo if ctx.state else None


def _rel(video_dir: Path, path: Path | None) -> str | None:
    return path.relative_to(video_dir).as_posix() if path else None


class PacoteAdapter:
    """Monta e valida o pacote. Falha (com a lista de problemas) em vez de levar lixo ao portão."""

    def __call__(self, ctx: StageContext) -> StageResult:
        package, problems = build_package(ctx.video_dir, ctx.slug, _state_title(ctx))
        if problems:
            raise RuntimeError("pacote de publicação com problemas: " + "; ".join(problems))
        data = {
            "slug": package.slug,
            "video": _rel(ctx.video_dir, package.video),
            "thumbnail": _rel(ctx.video_dir, package.thumbnail),
            "privacidade": "private",
            "titulo_origem": package.title_source,
            **package.metadata(),
        }
        _write_json(ctx.video_dir / OUT_DIR / "pacote.json", data)
        checklist = (
            "# Checklist de publicação\n\n"
            f"- [x] Título ({len(package.title)}/100, de {package.title_source}): {package.title}\n"
            f"- [x] Descrição ({len(package.description.encode('utf-8'))}/5000 bytes)\n"
            f"- [x] Vídeo: {data['video']}\n- [x] Miniatura: {data['thumbnail']}\n"
            f"- [x] Declara conteúdo sintético: {package.synthetic}\n"
            + "".join(f"- [ ] **Atenção, título divergente** em {c}\n" for c in package.title_conflicts)
            + "- [ ] Aprovar este portão = autorizar o envio **privado** ao YouTube.\n"
            + "- [ ] Depois: rever no Studio e tornar público manualmente.\n"
        )
        (ctx.video_dir / OUT_DIR / "checklist.md").write_text(checklist, encoding="utf-8")
        return StageResult(
            artifacts=[f"{OUT_DIR}/pacote.json", f"{OUT_DIR}/checklist.md"],
            note="pacote válido; aprovar autoriza o envio privado",
        )


@dataclass
class YouTubeAdapter:
    client: YouTubeClient | None = None  # None = simulação

    def __call__(self, ctx: StageContext) -> StageResult:
        out = ctx.video_dir / OUT_DIR / "youtube.json"
        done = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
        package, problems = build_package(ctx.video_dir, ctx.slug, _state_title(ctx))
        if problems:
            raise RuntimeError("; ".join(problems))
        if self.client is None:
            _write_json(out, {"dry_run": True, "enviaria": package.metadata(), "cota": QUOTA})
            return StageResult(artifacts=[f"{OUT_DIR}/youtube.json"], note="simulação: nada foi enviado")
        video_id = done.get("video_id")
        if not video_id:  # retomada depois de falha na miniatura não reenvia o vídeo
            video_id = self.client.upload_video(package)
            _write_json(out, {"video_id": video_id, "miniatura": False, "privacidade": "private"})
        if package.thumbnail and not done.get("miniatura"):
            try:
                self.client.set_thumbnail(video_id, package.thumbnail)
            except YouTubeError as exc:
                raise RuntimeError(f"vídeo {video_id} enviado, mas a miniatura falhou: {exc}") from exc
        _write_json(
            out,
            {
                "video_id": video_id,
                "miniatura": bool(package.thumbnail),
                "privacidade": "private",
                "studio": f"https://studio.youtube.com/video/{video_id}/edit",
            },
        )
        return StageResult(
            artifacts=[f"{OUT_DIR}/youtube.json"], note=f"enviado como PRIVADO: {video_id} (rever no Studio)"
        )


def publish_registry(live: bool = False) -> Registry:
    client = None
    if live:
        creds = Credentials.from_env()
        if creds is None:
            raise RuntimeError(
                "envio real pede YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET e YOUTUBE_REFRESH_TOKEN"
            )
        client = YouTubeClient(creds)
    return {"publicacao": PacoteAdapter(), "youtube": YouTubeAdapter(client)}
