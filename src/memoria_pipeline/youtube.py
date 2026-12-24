"""YouTube Data API v3: pacote de publicação, envio retomável e miniatura. Sem bibliotecas do Google (HTTP simples).

Regras de segurança do desenho:
- o envio é **sempre privado**; não existe opção de publicar. Tornar público é decisão humana, no Studio;
- por padrão é simulação (dry-run): sem credenciais, ou sem `live=True`, nada sai da máquina;
- o vídeo declara conteúdo sintético (`containsSyntheticMedia`), porque a produção usa voz e imagens geradas;
- credenciais só do ambiente (`YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`) e escopo
  mínimo (`youtube.upload`); nenhum segredo é gravado em arquivo nem em log.

Custo de cota: `videos.insert` custa 1600 unidades (padrão: 10 000 por dia) e `thumbnails.set` 50.
Projetos de API não auditados pelo Google podem ter os envios forçados para privado: aqui já é o que fazemos.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCOPE = "https://www.googleapis.com/auth/youtube.upload"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"
CHUNK = 8 * 1024 * 1024  # múltiplo de 256 KiB, exigência do envio retomável
QUOTA = {"videos.insert": 1600, "thumbnails.set": 50}
MAX_TITLE, MAX_DESCRIPTION_BYTES, MAX_TAGS_CHARS, MAX_THUMB_BYTES = 100, 5000, 500, 2 * 1024 * 1024
THUMB_PATTERNS = ("thumbnail/*.png", "thumbnail/*.jpg", "final/*thumbnail*.png", "final/*thumbnail*.jpg")
JSON_UTF8 = "application/json; charset=UTF-8"


class YouTubeError(RuntimeError):
    pass


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> dict[str, Any]:
        return json.loads(self.body.decode("utf-8")) if self.body else {}


Transport = Callable[[str, str, dict[str, str], "bytes | None"], Response]


def urllib_transport(method: str, url: str, headers: dict[str, str], body: bytes | None) -> Response:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise YouTubeError("só https")
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
    except urllib.error.HTTPError as err:  # 308 (retomar) e erros da API também são respostas
        return Response(err.code, {k.lower(): v for k, v in err.headers.items()}, err.read())


# --- pacote -----------------------------------------------------------------------------------------------------
@dataclass
class Package:
    slug: str
    video: Path
    title: str
    description: str
    tags: list[str] = field(default_factory=list)
    category_id: str = "24"  # Entretenimento; sobrescreva em publicacao/metadados.json
    language: str = "pt-BR"
    synthetic: bool = True
    thumbnail: Path | None = None
    title_source: str = ""  # de onde veio o título (ver `resolve_title`)
    title_conflicts: list[str] = field(default_factory=list)  # outras fontes com título diferente

    def metadata(self) -> dict[str, Any]:
        return {
            "snippet": {
                "title": self.title,
                "description": self.description,
                "tags": self.tags,
                "categoryId": self.category_id,
                "defaultLanguage": self.language,
                "defaultAudioLanguage": self.language,
            },
            "status": {
                "privacyStatus": "private",
                "selfDeclaredMadeForKids": False,
                "containsSyntheticMedia": self.synthetic,
                "embeddable": True,
            },
        }


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig").strip() if path.is_file() else ""


def _yaml_title(video_dir: Path) -> str:
    path = video_dir / "video.yaml"
    if not path.is_file():
        return ""
    from .legacy import load_legacy_yaml

    try:
        return str(load_legacy_yaml(path).get("titulo") or "").strip()
    except (OSError, ValueError, TypeError):
        return ""


def resolve_title(
    video_dir: Path, meta: dict[str, Any], state_title: str | None = None
) -> tuple[str, str, list[str]]:
    """(título, fonte, conflitos). Ordem: metadados.json > titulo.txt > estado importado > video.yaml.

    `titulo.txt` é o que o agente de roteiro escreve; `video.yaml` é o título do fluxo antigo. Se mais de uma fonte
    existir e divergir, vence a primeira da ordem e as outras voltam como conflitos, para o portão mostrar.
    """
    candidates = [
        ("publicacao/metadados.json", str(meta.get("titulo") or "").strip()),
        ("titulo.txt", _read(video_dir / "titulo.txt")),
        ("estado (video.yaml importado)", (state_title or "").strip()),
        ("video.yaml", _yaml_title(video_dir)),
    ]
    found = [(src, val) for src, val in candidates if val]
    if not found:
        return "", "", []
    source, title = found[0]
    conflicts = [f"{src}: {val}" for src, val in found[1:] if val != title]
    return title, source, conflicts


def _find_thumbnail(video_dir: Path, meta: dict[str, Any], problems: list[str]) -> Path | None:
    if meta.get("thumbnail"):
        thumb = (video_dir / meta["thumbnail"]).resolve()
        if not thumb.is_relative_to(video_dir.resolve()) or not thumb.is_file():
            problems.append(f"miniatura indicada não existe dentro do vídeo: {meta['thumbnail']}")
            return None
        return thumb
    found = sorted({p for pat in THUMB_PATTERNS for p in video_dir.glob(pat)})
    if len(found) > 1:
        names = ", ".join(p.name for p in found)
        problems.append(f"várias miniaturas ({names}): indique a escolhida em publicacao/metadados.json")
        return None
    return found[0] if found else None


def _check_text(package: Package, problems: list[str]) -> None:
    if not package.title:
        problems.append("título vazio (titulo.txt, video.yaml ou metadados.json)")
    if len(package.title) > MAX_TITLE:
        problems.append(f"título com {len(package.title)} caracteres (máximo {MAX_TITLE})")
    if not package.description:
        problems.append("descrição vazia (final/descricao.md)")
    if len(package.description.encode("utf-8")) > MAX_DESCRIPTION_BYTES:
        problems.append(f"descrição passa de {MAX_DESCRIPTION_BYTES} bytes")
    if any(ch in package.title + package.description for ch in "<>"):
        problems.append("título e descrição não podem ter < ou > (o YouTube recusa)")
    if sum(len(t) + 1 for t in package.tags) > MAX_TAGS_CHARS:
        problems.append(f"tags passam de {MAX_TAGS_CHARS} caracteres")


def build_package(video_dir: Path, slug: str, state_title: str | None = None) -> tuple[Package, list[str]]:
    """Reúne o que o YouTube pede e lista tudo que impede o envio. Não toca na rede."""
    problems: list[str] = []
    meta_file = video_dir / "publicacao" / "metadados.json"
    meta: dict[str, Any] = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.is_file() else {}
    video = video_dir / "final" / f"{slug}.mp4"
    if not video.is_file():
        problems.append(f"vídeo final ausente: final/{slug}.mp4")
    thumb = _find_thumbnail(video_dir, meta, problems)
    if thumb is None and not any("miniatura" in p for p in problems):
        problems.append("nenhuma miniatura (thumbnail/*.png ou final/*thumbnail*.png)")
    elif thumb is not None and thumb.stat().st_size > MAX_THUMB_BYTES:
        problems.append(f"miniatura com {thumb.stat().st_size} bytes (máximo {MAX_THUMB_BYTES})")
    title, title_source, title_conflicts = resolve_title(video_dir, meta, state_title)
    package = Package(
        slug=slug,
        video=video,
        title=title,
        title_source=title_source,
        title_conflicts=title_conflicts,
        description=_read(video_dir / "final" / "descricao.md"),
        tags=list(meta.get("tags", [])),
        category_id=str(meta.get("categoryId", "24")),
        language=str(meta.get("defaultLanguage", "pt-BR")),
        synthetic=bool(meta.get("containsSyntheticMedia", True)),
        thumbnail=thumb,
    )
    _check_text(package, problems)
    return package, problems


# --- credenciais e cliente ----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Credentials:
    client_id: str
    client_secret: str
    refresh_token: str

    @classmethod
    def from_env(cls) -> Credentials | None:
        vals = [
            os.environ.get(k) for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN")
        ]
        return cls(*vals) if all(vals) else None  # type: ignore[arg-type]


class YouTubeClient:
    def __init__(
        self,
        creds: Credentials,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        chunk: int = CHUNK,
    ):
        self.creds, self.transport, self.sleep, self.chunk = creds, transport, sleep, chunk
        self._token: str | None = None

    def access_token(self) -> str:
        if self._token is None:
            form = urllib.parse.urlencode(
                {
                    "client_id": self.creds.client_id,
                    "client_secret": self.creds.client_secret,
                    "refresh_token": self.creds.refresh_token,
                    "grant_type": "refresh_token",
                }
            ).encode()
            resp = self.transport(
                "POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, form
            )
            token = resp.json().get("access_token") if resp.status == 200 else None
            if not token:
                raise YouTubeError(f"não obtive token de acesso (HTTP {resp.status}); refaça `youtube-auth`")
            self._token = token
        return self._token

    def _auth(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.access_token()}", **(extra or {})}

    def upload_video(self, package: Package) -> str:
        size = package.video.stat().st_size
        start = self.transport(
            "POST",
            f"{UPLOAD_URL}?uploadType=resumable&part=snippet,status",
            self._auth(
                {
                    "Content-Type": JSON_UTF8,
                    "X-Upload-Content-Length": str(size),
                    "X-Upload-Content-Type": "video/mp4",
                }
            ),
            json.dumps(package.metadata(), ensure_ascii=False).encode("utf-8"),
        )
        session = start.headers.get("location")
        if start.status != 200 or not session:
            raise YouTubeError(
                f"envio recusado ao abrir a sessão (HTTP {start.status}): {start.body[:300]!r}"
            )
        return self._send_chunks(session, package.video, size)

    def _send_chunks(self, session: str, video: Path, size: int, max_failures: int = 5) -> str:
        offset, failures = 0, 0
        with video.open("rb") as fh:
            while True:
                fh.seek(offset)
                data = fh.read(self.chunk)
                end = offset + len(data) - 1
                resp = self.transport(
                    "PUT",
                    session,
                    self._auth(
                        {"Content-Type": "video/mp4", "Content-Range": f"bytes {offset}-{end}/{size}"}
                    ),
                    data,
                )
                if resp.status in (200, 201):
                    return self._video_id(resp)
                if resp.status == 308:
                    offset, failures = self._confirmed(resp, size), 0
                elif resp.status >= 500 or resp.status == 429:
                    failures += 1
                    if failures > max_failures:
                        raise YouTubeError(f"envio falhou {failures} vezes seguidas (HTTP {resp.status})")
                    self.sleep(min(2**failures, 30))
                    offset = self._resume_offset(session, size)
                else:
                    raise YouTubeError(f"envio recusado (HTTP {resp.status}): {resp.body[:300]!r}")

    @staticmethod
    def _confirmed(resp: Response, size: int) -> int:
        """Primeiro byte que o servidor ainda não tem (cabeçalho `Range: bytes=0-N`)."""
        rng = resp.headers.get("range", "")
        return min(int(rng.rsplit("-", 1)[1]) + 1, size) if "-" in rng else 0

    def _resume_offset(self, session: str, size: int) -> int:
        resp = self.transport("PUT", session, self._auth({"Content-Range": f"bytes */{size}"}), b"")
        return self._confirmed(resp, size) if resp.status == 308 else 0

    @staticmethod
    def _video_id(resp: Response) -> str:
        vid = resp.json().get("id")
        if not vid:
            raise YouTubeError("a API não devolveu o id do vídeo")
        return str(vid)

    def set_thumbnail(self, video_id: str, thumb: Path) -> None:
        ctype = "image/png" if thumb.suffix.lower() == ".png" else "image/jpeg"
        resp = self.transport(
            "POST",
            f"{THUMB_URL}?videoId={urllib.parse.quote(video_id)}&uploadType=media",
            self._auth({"Content-Type": ctype}),
            thumb.read_bytes(),
        )
        if resp.status != 200:
            raise YouTubeError(f"miniatura recusada (HTTP {resp.status}): {resp.body[:300]!r}")


# --- autorização (uma vez, na máquina do dono) ---------------------------------------------------------------------
def authorization_url(client_id: str, redirect_uri: str, state: str) -> str:
    query = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "state": state,
        }
    )
    return f"{AUTH_URL}?{query}"


def exchange_code(
    client_id: str, client_secret: str, code: str, redirect_uri: str, transport: Transport = urllib_transport
) -> str:
    """Troca o código de autorização pelo refresh token."""
    form = urllib.parse.urlencode(
        {
            "client_id": client_id,
            "client_secret": client_secret,
            "code": code,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        }
    ).encode()
    resp = transport("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"}, form)
    token = resp.json().get("refresh_token") if resp.status == 200 else None
    if not token:
        raise YouTubeError(f"Google não devolveu refresh token (HTTP {resp.status})")
    return str(token)
