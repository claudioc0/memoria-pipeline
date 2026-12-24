"""Estágios de divulgação: `divulgacao` (pacote de Reels + autorização humana) e `meta` (publicação no Instagram).

Como o Instagram publica na hora, o portão vem antes e o padrão é simulação. Cada Short guarda o progresso em
`divulgacao/meta.json` (contêiner, mídia publicada): repetir o estágio nunca publica duas vezes o mesmo Short.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from .adapters import Registry, StageContext, StageResult
from .meta import MetaClient, MetaCredentials, build_reels, dump

OUT = "divulgacao"


class PacoteReelsAdapter:
    def __call__(self, ctx: StageContext) -> StageResult:
        pkg, problems = build_reels(ctx.video_dir)
        if problems:
            raise RuntimeError("pacote de divulgação com problemas: " + "; ".join(problems))
        out = ctx.video_dir / OUT
        out.mkdir(parents=True, exist_ok=True)
        lines = ["# Divulgação no Instagram (Reels)\n"]
        for r in pkg.reels:
            lines.append(f"## {r.video.name}\n\n{r.caption}\n")
        lines.append(
            "**Atenção:** o Instagram publica **na hora** e não tem modo privado. "
            "Aprovar este portão autoriza publicar estes Reels.\n"
        )
        (out / "reels.md").write_text("\n".join(lines), encoding="utf-8")
        return StageResult(artifacts=[f"{OUT}/reels.md"], note=f"{len(pkg.reels)} Reel(s); aprovar publica")


@dataclass
class MetaAdapter:
    client: MetaClient | None = None  # None = simulação

    def __call__(self, ctx: StageContext) -> StageResult:
        pkg, problems = build_reels(ctx.video_dir)
        if problems:
            raise RuntimeError("; ".join(problems))
        out = ctx.video_dir / OUT / "meta.json"
        if self.client is None:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(
                dump(
                    {
                        "dry_run": True,
                        "publicaria": [{"arquivo": r.video.name, "legenda": r.caption} for r in pkg.reels],
                    }
                ),
                encoding="utf-8",
            )
            return StageResult(artifacts=[f"{OUT}/meta.json"], note="simulação: nada foi publicado")
        progress = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
        for reel in pkg.reels:
            self._one(reel, progress.setdefault(reel.video.name, {}), lambda: self._save(out, progress))
        done = [p["media_id"] for p in progress.values()]
        return StageResult(artifacts=[f"{OUT}/meta.json"], note=f"{len(done)} Reel(s) publicado(s)")

    @staticmethod
    def _save(path: Path, progress: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dump(progress), encoding="utf-8")

    def _one(self, reel, state: dict, save) -> None:
        assert self.client is not None
        if state.get("media_id"):
            return  # já publicado em tentativa anterior
        if not state.get("container"):
            state["container"], state["uri"] = self.client.create_container(reel.caption)
            save()
        if not state.get("enviado"):  # falha no envio do arquivo: a retomada reaproveita o contêiner
            self.client.upload(state["uri"], reel.video)
            state["enviado"] = True
            save()
        self.client.wait_ready(state["container"])
        state["media_id"] = self.client.publish(state["container"])
        save()
        state["permalink"] = self.client.permalink(state["media_id"])
        save()


def divulgacao_registry(live: bool = False) -> Registry:
    client = None
    if live:
        creds = MetaCredentials.from_env()
        if creds is None:
            raise RuntimeError("publicação real pede META_ACCESS_TOKEN e META_IG_USER_ID no ambiente")
        client = MetaClient(creds)
    return {"divulgacao": PacoteReelsAdapter(), "meta": MetaAdapter(client)}
