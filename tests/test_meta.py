import json
import urllib.parse

import pytest

from memoria_pipeline.adapters import StageContext
from memoria_pipeline.divulgacao import MetaAdapter, PacoteReelsAdapter, divulgacao_registry
from memoria_pipeline.meta import (
    MetaClient,
    MetaCredentials,
    MetaError,
    build_reels,
)
from memoria_pipeline.stages import BY_ID
from memoria_pipeline.youtube import Response

CREDS = MetaCredentials("TOKEN", "1789", "v23.0")
UPLOAD = "https://rupload.facebook.com/ig-api-upload/v23.0/CONT1"


class FakeGraph:
    """Simula a Graph API: contêiner, envio direto, processamento em etapas, publicação."""

    def __init__(self, fail_upload_once=False, final_status="FINISHED", polls_before_ready=2):
        self.calls, self.uploaded, self.published = [], None, 0
        self.fail_upload_once, self.final_status, self.polls = (
            fail_upload_once,
            final_status,
            polls_before_ready,
        )
        self.containers = 0

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers))
        if url.startswith("https://rupload.facebook.com"):
            assert headers["Authorization"] == "OAuth TOKEN" and headers["offset"] == "0"
            if self.fail_upload_once:
                self.fail_upload_once = False
                return Response(500, {}, b"{}")
            self.uploaded = len(body)
            assert headers["file_size"] == str(len(body))
            return Response(200, {}, b'{"success":true}')
        assert headers["Authorization"] == "Bearer TOKEN" and "TOKEN" not in url  # token só em cabeçalho
        path = urllib.parse.urlsplit(url).path
        form = urllib.parse.parse_qs(body.decode()) if body else {}
        if path.endswith("/1789/media"):
            assert form["media_type"] == ["REELS"] and form["upload_type"] == ["resumable"]
            self.containers += 1
            return Response(200, {}, json.dumps({"id": "CONT1", "uri": UPLOAD}).encode())
        if path.endswith("/CONT1"):
            self.polls -= 1
            code = "IN_PROGRESS" if self.polls > 0 else self.final_status
            return Response(200, {}, json.dumps({"status_code": code}).encode())
        if path.endswith("/media_publish"):
            assert form["creation_id"] == ["CONT1"]
            self.published += 1
            return Response(200, {}, b'{"id":"MEDIA9"}')
        if path.endswith("/MEDIA9"):
            return Response(200, {}, b'{"permalink":"https://instagram.com/reel/abc/"}')
        if path.endswith("/1789"):
            return Response(200, {}, b'{"id":"1789","username":"canal"}')
        raise AssertionError(url)


def make_shorts(tmp_path, captions=("Legenda 1 #ônibus",)):
    v = tmp_path / "video"
    (v / "shorts").mkdir(parents=True)
    for i, cap in enumerate(captions, 1):
        (v / "shorts" / f"{i:02d}.mp4").write_bytes(b"x" * 300)
        if cap is not None:
            (v / "shorts" / f"{i:02d}.txt").write_text(cap, encoding="utf-8")
    return v


def ctx(v, stage):
    return StageContext(BY_ID[stage], None, "demo", v)


def client(api):
    return MetaClient(CREDS, api, sleep=lambda s: None)


def test_reel_flow_uploads_waits_and_publishes_once(tmp_path):
    v = make_shorts(tmp_path)
    api = FakeGraph()
    res = MetaAdapter(client(api))(ctx(v, "meta"))
    assert api.uploaded == 300 and api.published == 1
    saved = json.loads((v / "divulgacao" / "meta.json").read_text(encoding="utf-8"))["01.mp4"]
    assert saved["media_id"] == "MEDIA9" and saved["permalink"].endswith("/abc/")
    assert "1 Reel" in res.note
    MetaAdapter(client(api))(ctx(v, "meta"))  # repetir não publica de novo
    assert api.published == 1 and api.containers == 1


def test_failed_upload_resumes_without_a_second_container_or_post(tmp_path):
    v = make_shorts(tmp_path)
    api = FakeGraph(fail_upload_once=True)
    with pytest.raises(MetaError, match="recusado"):
        MetaAdapter(client(api))(ctx(v, "meta"))
    assert api.published == 0
    MetaAdapter(client(api))(ctx(v, "meta"))
    assert api.containers == 1 and api.uploaded == 300 and api.published == 1


def test_processing_error_does_not_publish(tmp_path):
    v = make_shorts(tmp_path)
    api = FakeGraph(final_status="ERROR")
    with pytest.raises(MetaError, match="ERROR"):
        MetaAdapter(client(api))(ctx(v, "meta"))
    assert api.published == 0


def test_never_sends_the_token_to_an_unexpected_host(tmp_path):
    with pytest.raises(MetaError, match="inesperado"):
        client(FakeGraph()).upload("https://evil.example/ig-api-upload/x", tmp_path / "x.mp4")


def test_gives_up_when_instagram_never_finishes(tmp_path):
    api = FakeGraph(polls_before_ready=10**6)
    c = MetaClient(CREDS, api, sleep=lambda s: None, poll_attempts=3)
    with pytest.raises(MetaError, match="a tempo"):
        c.wait_ready("CONT1")


def test_dry_run_publishes_nothing(tmp_path):
    v = make_shorts(tmp_path)
    MetaAdapter(None)(ctx(v, "meta"))
    data = json.loads((v / "divulgacao" / "meta.json").read_text(encoding="utf-8"))
    assert data["dry_run"] is True and data["publicaria"][0]["arquivo"] == "01.mp4"


@pytest.mark.parametrize(
    ("captions", "expected"),
    [
        ((None,), "falta a legenda"),
        (("x" * 2201,), "2201 caracteres"),
        (("#a " * 31,), "hashtags"),
    ],
)
def test_package_rules_block_before_the_gate(tmp_path, captions, expected):
    v = make_shorts(tmp_path, captions)
    assert any(expected in p for p in build_reels(v)[1])
    with pytest.raises(RuntimeError, match=expected):
        PacoteReelsAdapter()(ctx(v, "divulgacao"))
    with pytest.raises(RuntimeError, match=expected):
        MetaAdapter(None)(ctx(v, "meta"))  # o estágio de envio revalida, não confia no portão


def test_gate_artifact_warns_that_publishing_is_immediate(tmp_path):
    v = make_shorts(tmp_path)
    PacoteReelsAdapter()(ctx(v, "divulgacao"))
    assert "publica **na hora**" in (v / "divulgacao" / "reels.md").read_text(encoding="utf-8")
    assert BY_ID["divulgacao"].gate and not BY_ID["meta"].gate


def test_live_needs_credentials_and_whoami_checks_the_account(monkeypatch):
    monkeypatch.delenv("META_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("META_IG_USER_ID", raising=False)
    assert divulgacao_registry(False)["meta"].client is None
    with pytest.raises(RuntimeError, match="META_ACCESS_TOKEN"):
        divulgacao_registry(True)
    assert client(FakeGraph()).whoami()["username"] == "canal"


def test_api_errors_surface_the_message_without_the_token():
    def denied(method, url, headers, body):
        return Response(400, {}, b'{"error":{"message":"Invalid OAuth access token."}}')

    with pytest.raises(MetaError) as err:
        MetaClient(CREDS, denied).whoami()
    assert "Invalid OAuth" in str(err.value) and "TOKEN" not in str(err.value)
