"""Meta Graph API: publicação de Reels no Instagram (conta profissional) com envio direto do arquivo.

Diferente do YouTube, o Instagram **não tem envio privado**: `media_publish` publica na hora. Por isso:
- só roda depois de um portão humano (estágio `divulgacao`) e, por padrão, só simula;
- o envio real exige `--meta-live` e as credenciais no ambiente (`META_ACCESS_TOKEN`, `META_IG_USER_ID`);
- o progresso (contêiner criado, mídia publicada) é gravado a cada passo: uma nova tentativa não duplica postagem.

O arquivo sobe pelo envio retomável do Instagram (`rupload.facebook.com`), então não é preciso hospedar o vídeo
numa URL pública. O token vai em cabeçalho, nunca na URL nem em log. Versão da API em `META_GRAPH_VERSION`.
Limites que a Meta impõe: 100 publicações por 24 h por conta; legenda até 2 200 caracteres e 30 hashtags.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .youtube import Response, Transport, urllib_transport

GRAPH = "https://graph.facebook.com"
RUPLOAD = "https://rupload.facebook.com/ig-api-upload"
DEFAULT_VERSION = "v23.0"
MAX_CAPTION, MAX_HASHTAGS, MAX_VIDEO_BYTES = 2200, 30, 300 * 1024 * 1024
FORM = {"Content-Type": "application/x-www-form-urlencoded"}


class MetaError(RuntimeError):
    pass


@dataclass(frozen=True)
class MetaCredentials:
    access_token: str
    ig_user_id: str
    version: str = DEFAULT_VERSION

    @classmethod
    def from_env(cls) -> MetaCredentials | None:
        token, ig = os.environ.get("META_ACCESS_TOKEN"), os.environ.get("META_IG_USER_ID")
        if not token or not ig:
            return None
        return cls(token, ig, os.environ.get("META_GRAPH_VERSION") or DEFAULT_VERSION)


@dataclass
class Reel:
    video: Path
    caption: str


@dataclass
class ReelPackage:
    reels: list[Reel] = field(default_factory=list)


def build_reels(video_dir: Path) -> tuple[ReelPackage, list[str]]:
    """Cada `shorts/NOME.mp4` precisa de `shorts/NOME.txt` com a legenda. Lista o que impede a publicação."""
    problems: list[str] = []
    pkg = ReelPackage()
    videos = sorted((video_dir / "shorts").glob("*.mp4"))
    if not videos:
        problems.append("nenhum Short em shorts/*.mp4")
    for video in videos:
        cap_file = video.with_suffix(".txt")
        caption = cap_file.read_text(encoding="utf-8-sig").strip() if cap_file.is_file() else ""
        if not caption:
            problems.append(f"{video.name}: falta a legenda em {cap_file.name}")
        if len(caption) > MAX_CAPTION:
            problems.append(f"{video.name}: legenda com {len(caption)} caracteres (máximo {MAX_CAPTION})")
        if caption.count("#") > MAX_HASHTAGS:
            problems.append(f"{video.name}: mais de {MAX_HASHTAGS} hashtags")
        if video.stat().st_size > MAX_VIDEO_BYTES:
            problems.append(f"{video.name}: {video.stat().st_size} bytes (máximo {MAX_VIDEO_BYTES})")
        pkg.reels.append(Reel(video, caption))
    return pkg, problems


class MetaClient:
    def __init__(
        self,
        creds: MetaCredentials,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float = 5,
        poll_attempts: int = 60,
    ):
        self.creds, self.transport, self.sleep = creds, transport, sleep
        self.poll_seconds, self.poll_attempts = poll_seconds, poll_attempts

    def _url(self, path: str, **query: str) -> str:
        base = f"{GRAPH}/{self.creds.version}/{path}"
        return base + ("?" + urllib.parse.urlencode(query) if query else "")

    def _call(self, method: str, url: str, form: dict[str, str] | None = None) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.creds.access_token}"}
        body = None
        if form is not None:
            headers.update(FORM)
            body = urllib.parse.urlencode(form).encode()
        resp = self.transport(method, url, headers, body)
        data = self._json(resp)
        if resp.status >= 400 or "error" in data:
            err = data.get("error", {})
            raise MetaError(f"Graph API HTTP {resp.status}: {err.get('message', resp.body[:200])!s}")
        return data

    @staticmethod
    def _json(resp: Response) -> dict[str, Any]:
        try:
            return resp.json()
        except ValueError:
            return {}

    def whoami(self) -> dict[str, Any]:
        """Confere token e conta sem publicar nada."""
        return self._call("GET", self._url(self.creds.ig_user_id, fields="id,username"))

    def create_container(self, caption: str) -> tuple[str, str]:
        data = self._call(
            "POST",
            self._url(f"{self.creds.ig_user_id}/media"),
            {"media_type": "REELS", "upload_type": "resumable", "caption": caption, "share_to_feed": "true"},
        )
        if "id" not in data or "uri" not in data:
            raise MetaError("a API não devolveu o contêiner de envio")
        return str(data["id"]), str(data["uri"])

    def upload(self, upload_uri: str, video: Path) -> None:
        if not upload_uri.startswith(f"{RUPLOAD}/"):
            raise MetaError("endereço de envio inesperado")  # nunca mandar o token para outro host
        data = video.read_bytes()
        headers = {
            "Authorization": f"OAuth {self.creds.access_token}",
            "offset": "0",
            "file_size": str(len(data)),
        }
        resp = self.transport("POST", upload_uri, headers, data)
        if resp.status != 200 or not self._json(resp).get("success", True):
            raise MetaError(f"envio do arquivo recusado (HTTP {resp.status}): {resp.body[:200]!r}")

    def wait_ready(self, container: str) -> None:
        status = "?"
        for _ in range(self.poll_attempts):
            data = self._call("GET", self._url(container, fields="status_code,status"))
            status = str(data.get("status_code", "?"))
            if status == "FINISHED":
                return
            if status in ("ERROR", "EXPIRED"):
                raise MetaError(f"processamento falhou ({status}): {data.get('status', '')}")
            self.sleep(self.poll_seconds)
        raise MetaError(f"o Instagram não terminou de processar a tempo (último estado: {status})")

    def publish(self, container: str) -> str:
        data = self._call(
            "POST", self._url(f"{self.creds.ig_user_id}/media_publish"), {"creation_id": container}
        )
        if "id" not in data:
            raise MetaError("a API não devolveu o id da mídia publicada")
        return str(data["id"])

    def permalink(self, media_id: str) -> str | None:
        return self._call("GET", self._url(media_id, fields="permalink")).get("permalink")


def dump(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
