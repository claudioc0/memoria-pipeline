import json
import urllib.parse

import pytest

from memoria_pipeline.adapters import StageContext
from memoria_pipeline.publish import PacoteAdapter, YouTubeAdapter, publish_registry
from memoria_pipeline.stages import BY_ID
from memoria_pipeline.youtube import (
    Credentials,
    Response,
    YouTubeClient,
    YouTubeError,
    authorization_url,
    build_package,
    exchange_code,
)

CREDS = Credentials("cid", "csecret", "rtoken")
SESSION = "https://upload.example/session/1"


class FakeYouTube:
    """Simula o servidor no nível HTTP: token, sessão retomável (com queda opcional), miniatura."""

    def __init__(self, fail_once_at=None, refuse=None):
        self.calls, self.received, self.fail_once_at = [], bytearray(), fail_once_at
        self.refuse, self.thumb = refuse, None

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url.split("?")[0], headers))
        if url.endswith("/token"):
            form = urllib.parse.parse_qs(body.decode())
            ok = form["refresh_token"] == ["rtoken"] and form["grant_type"] == ["refresh_token"]
            return Response(200, {}, b'{"access_token":"AT"}') if ok else Response(400, {}, b"{}")
        assert headers["Authorization"] == "Bearer AT"
        if "uploadType=resumable" in url:
            self.metadata = json.loads(body)
            if self.refuse:
                return Response(self.refuse, {}, b'{"error":"quota"}')
            return Response(200, {"location": SESSION}, b"")
        if url == SESSION:
            return self._chunk(headers, body)
        if "thumbnails/set" in url:
            self.thumb = (url, headers["Content-Type"], len(body))
            return Response(200, {}, b"{}")
        raise AssertionError(url)

    def _chunk(self, headers, body):
        rng = headers["Content-Range"]
        if rng.startswith("bytes */"):  # consulta de retomada
            n = len(self.received)
            return Response(308, {"range": f"bytes=0-{n - 1}"} if n else {}, b"")
        start, total = int(rng.split()[1].split("-")[0]), int(rng.split("/")[1])
        if self.fail_once_at is not None and start == self.fail_once_at:
            self.fail_once_at = None
            return Response(503, {}, b"")
        assert start == len(self.received)
        self.received += body
        if len(self.received) < total:
            return Response(308, {"range": f"bytes=0-{len(self.received) - 1}"}, b"")
        return Response(200, {}, b'{"id":"VID123"}')


def make_video(tmp_path, slug="demo", size=1000, title="Como a Viação Exemplo SUMIU?", thumbs=("t.png",)):
    v = tmp_path / "video"
    (v / "final").mkdir(parents=True)
    (v / "thumbnail").mkdir()
    (v / "final" / f"{slug}.mp4").write_bytes((bytes(range(256)) * (size // 256 + 1))[:size])
    (v / "titulo.txt").write_text(title, encoding="utf-8")
    (v / "final" / "descricao.md").write_text("Descrição.\n\nCréditos: ...", encoding="utf-8")
    for t in thumbs:
        (v / "thumbnail" / t).write_bytes(b"\x89PNG....")
    return v


def ctx(video_dir, stage, slug="demo"):
    return StageContext(BY_ID[stage], None, slug, video_dir)


def test_upload_is_private_and_declares_synthetic_media(tmp_path):
    v = make_video(tmp_path)
    pkg, problems = build_package(v, "demo")
    assert problems == []
    api = FakeYouTube()
    client = YouTubeClient(CREDS, api, sleep=lambda s: None, chunk=256)
    assert client.upload_video(pkg) == "VID123"
    assert bytes(api.received) == pkg.video.read_bytes()
    status = api.metadata["status"]
    assert status["privacyStatus"] == "private" and status["containsSyntheticMedia"] is True
    assert status["selfDeclaredMadeForKids"] is False


def test_interrupted_upload_resumes_without_resending(tmp_path):
    v = make_video(tmp_path, size=1000)
    pkg, _ = build_package(v, "demo")
    api = FakeYouTube(fail_once_at=512)
    client = YouTubeClient(CREDS, api, sleep=lambda s: None, chunk=256)
    assert client.upload_video(pkg) == "VID123"
    assert bytes(api.received) == pkg.video.read_bytes()  # sem buraco e sem byte repetido


def test_repeated_failures_give_up(tmp_path):
    v = make_video(tmp_path, size=600)
    pkg, _ = build_package(v, "demo")

    def always_down(method, url, headers, body):
        if url.endswith("/token"):
            return Response(200, {}, b'{"access_token":"AT"}')
        if "uploadType=resumable" in url:
            return Response(200, {"location": SESSION}, b"")
        return Response(503, {}, b"")

    with pytest.raises(YouTubeError, match="falhou"):
        YouTubeClient(CREDS, always_down, sleep=lambda s: None, chunk=256).upload_video(pkg)


def test_api_refusals_and_bad_refresh_token(tmp_path):
    pkg, _ = build_package(make_video(tmp_path), "demo")
    with pytest.raises(YouTubeError, match="recusado"):
        YouTubeClient(CREDS, FakeYouTube(refuse=403), sleep=lambda s: None).upload_video(pkg)
    with pytest.raises(YouTubeError, match="token"):
        YouTubeClient(Credentials("cid", "csecret", "revogado"), FakeYouTube()).access_token()


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"title": "x" * 101}, "101 caracteres"),
        ({"title": "Título <b>"}, "< ou >"),
        ({"thumbs": ("a.png", "b.png")}, "várias miniaturas"),
        ({"thumbs": ()}, "nenhuma miniatura"),
    ],
)
def test_package_rules(tmp_path, kwargs, expected):
    _, problems = build_package(make_video(tmp_path, **kwargs), "demo")
    assert any(expected in p for p in problems), problems


def test_metadata_file_picks_thumbnail_and_stays_inside_the_video(tmp_path):
    v = make_video(tmp_path, thumbs=("a.png", "b.png"))
    (v / "publicacao").mkdir()
    (v / "publicacao" / "metadados.json").write_text(
        json.dumps({"thumbnail": "thumbnail/b.png", "tags": ["ônibus"], "categoryId": "27"}), encoding="utf-8"
    )
    pkg, problems = build_package(v, "demo")
    assert problems == [] and pkg.thumbnail.name == "b.png" and pkg.category_id == "27"
    (v / "publicacao" / "metadados.json").write_text('{"thumbnail": "../../fora.png"}', encoding="utf-8")
    assert any("miniatura indicada" in p for p in build_package(v, "demo")[1])


def test_gate_stage_blocks_an_invalid_package_instead_of_asking_approval(tmp_path):
    v = make_video(tmp_path, title="")
    with pytest.raises(RuntimeError, match="título vazio"):
        PacoteAdapter()(ctx(v, "publicacao"))


def test_dry_run_sends_nothing_and_live_uploads_once(tmp_path):
    v = make_video(tmp_path)
    res = PacoteAdapter()(ctx(v, "publicacao"))
    assert "publicacao/pacote.json" in res.artifacts and (v / "publicacao" / "checklist.md").exists()

    YouTubeAdapter(None)(ctx(v, "youtube"))
    dry = json.loads((v / "publicacao" / "youtube.json").read_text(encoding="utf-8"))
    assert dry["dry_run"] is True and dry["enviaria"]["status"]["privacyStatus"] == "private"

    (v / "publicacao" / "youtube.json").unlink()
    api = FakeYouTube()
    adapter = YouTubeAdapter(YouTubeClient(CREDS, api, sleep=lambda s: None))
    result = adapter(ctx(v, "youtube"))
    assert "PRIVADO" in result.note and api.thumb[1] == "image/png"
    sent = json.loads((v / "publicacao" / "youtube.json").read_text(encoding="utf-8"))
    assert sent["video_id"] == "VID123" and sent["privacidade"] == "private"

    posts = sum(1 for m, u, _ in api.calls if "videos" in u and m == "POST")
    adapter(ctx(v, "youtube"))  # segunda execução não reenvia o vídeo
    assert sum(1 for m, u, _ in api.calls if "videos" in u and m == "POST") == posts


def test_thumbnail_failure_keeps_the_video_id_for_the_retry(tmp_path):
    v = make_video(tmp_path)

    class NoThumb(FakeYouTube):
        def __call__(self, method, url, headers, body):
            if "thumbnails/set" in url:
                return Response(403, {}, b"{}")
            return super().__call__(method, url, headers, body)

    with pytest.raises(RuntimeError, match="VID123"):
        YouTubeAdapter(YouTubeClient(CREDS, NoThumb(), sleep=lambda s: None))(ctx(v, "youtube"))
    saved = json.loads((v / "publicacao" / "youtube.json").read_text(encoding="utf-8"))
    assert saved["video_id"] == "VID123" and saved["miniatura"] is False


def test_live_mode_requires_credentials(monkeypatch):
    for k in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    assert publish_registry(False)["youtube"].client is None
    with pytest.raises(RuntimeError, match="YOUTUBE_CLIENT_ID"):
        publish_registry(True)


def test_authorization_flow_uses_minimal_scope_and_offline_access():
    url = authorization_url("cid", "http://127.0.0.1:1", "st")
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    assert q["scope"] == ["https://www.googleapis.com/auth/youtube.upload"]
    assert q["access_type"] == ["offline"] and q["state"] == ["st"]

    def ok(method, url, headers, body):
        assert b"grant_type=authorization_code" in body
        return Response(200, {}, b'{"refresh_token":"RT"}')

    assert exchange_code("cid", "sec", "code", "http://127.0.0.1:1", ok) == "RT"
    with pytest.raises(YouTubeError):
        exchange_code("cid", "sec", "code", "http://127.0.0.1:1", lambda *a: Response(400, {}, b"{}"))


# --- título: de onde vem -------------------------------------------------------------------------------------
def _no_txt_title(v):
    (v / "titulo.txt").unlink()


def test_title_falls_back_to_the_legacy_video_yaml(tmp_path):
    v = make_video(tmp_path)
    _no_txt_title(v)
    (v / "video.yaml").write_text(
        "tema: X\nslug: demo\ntitulo: Por que a MARCA é VERMELHA?\n", encoding="utf-8"
    )
    pkg, problems = build_package(v, "demo")
    assert problems == [] and pkg.title == "Por que a MARCA é VERMELHA?"
    assert pkg.title_source == "video.yaml" and pkg.title_conflicts == []


def test_title_from_a_hand_edited_yaml_that_needs_repair(tmp_path):
    v = make_video(tmp_path)
    _no_txt_title(v)
    # dois-pontos sem aspas quebram o YAML: o reparo do importador legado também vale aqui
    (v / "video.yaml").write_text(
        "tema: X\nslug: demo\ntitulo: Viação: a empresa que SUMIU?\n", encoding="utf-8"
    )
    assert build_package(v, "demo")[0].title == "Viação: a empresa que SUMIU?"


def test_title_from_the_imported_state_when_files_have_none(tmp_path):
    v = make_video(tmp_path)
    _no_txt_title(v)
    pkg, problems = build_package(v, "demo", state_title="Título do estado")
    assert problems == [] and pkg.title_source == "estado (video.yaml importado)"


def test_precedence_and_conflicts_are_reported_not_hidden(tmp_path):
    v = make_video(tmp_path, title="Título do roteiro")
    (v / "video.yaml").write_text("titulo: Título antigo\n", encoding="utf-8")
    pkg, _ = build_package(v, "demo", state_title="Título antigo")
    assert pkg.title == "Título do roteiro" and pkg.title_source == "titulo.txt"
    assert pkg.title_conflicts == [
        "estado (video.yaml importado): Título antigo",
        "video.yaml: Título antigo",
    ]
    (v / "publicacao").mkdir()
    (v / "publicacao" / "metadados.json").write_text('{"titulo": "Título manual"}', encoding="utf-8")
    assert build_package(v, "demo")[0].title == "Título manual"


def test_checklist_shows_the_title_source_and_flags_divergence(tmp_path):
    v = make_video(tmp_path, title="Título do roteiro")
    (v / "video.yaml").write_text("titulo: Outro título\n", encoding="utf-8")
    PacoteAdapter()(ctx(v, "publicacao"))
    text = (v / "publicacao" / "checklist.md").read_text(encoding="utf-8")
    assert "de titulo.txt" in text and "título divergente" in text and "Outro título" in text
    assert (
        json.loads((v / "publicacao" / "pacote.json").read_text(encoding="utf-8"))["titulo_origem"]
        == "titulo.txt"
    )


def test_adapter_uses_the_title_in_the_state_snapshot(tmp_path):
    from memoria_pipeline.state import VideoState

    v = make_video(tmp_path)
    _no_txt_title(v)
    state = VideoState.new("demo", "Tema", ["publicacao"], titulo="Título do estado")
    c = StageContext(BY_ID["publicacao"], None, "demo", v, state=state)
    PacoteAdapter()(c)
    assert (
        json.loads((v / "publicacao" / "pacote.json").read_text(encoding="utf-8"))["snippet"]["title"]
        == "Título do estado"
    )


def test_no_title_anywhere_is_still_a_blocking_problem(tmp_path):
    v = make_video(tmp_path)
    _no_txt_title(v)
    assert any("título vazio" in p for p in build_package(v, "demo")[1])
