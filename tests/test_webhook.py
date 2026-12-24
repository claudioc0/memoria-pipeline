import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from memoria_pipeline.adapters import stub_registry
from memoria_pipeline.api import create_app
from memoria_pipeline.events import EventLog
from memoria_pipeline.webhook import make_notifier, notifier_from_env, sign, verify

N8N = Path(__file__).resolve().parents[1] / "integrations" / "n8n"


class Receiver:
    """Receptor HTTP de verdade, numa porta livre: guarda o que chegou."""

    def __init__(self, status=200):
        self.got: list[tuple[dict, bytes]] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.got.append((dict(self.headers), body))
                self.send_response(status)
                self.end_headers()

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_port}/hook"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def receiver():
    r = Receiver()
    yield r
    r.close()


def client(tmp_path, notifier):
    app = create_app(
        tmp_path, stub_registry, background=False, notifier=notifier, public_url="http://x:8000/"
    )
    return TestClient(app)


def test_gate_opening_posts_signed_payload(tmp_path, receiver):
    c = client(tmp_path, make_notifier(receiver.url, secret="s3", token="tk"))
    c.post("/api/runs", json={"slug": "demo", "tema": "Tema", "chapters": 2})
    c.post("/api/runs/demo/run")
    headers, body = receiver.got[0]
    payload = json.loads(body)
    assert payload["event"] == "gate_opened" and payload["slug"] == "demo"
    assert payload["gate"]["stage"] == "pauta" and payload["url"] == "http://x:8000/#demo"
    assert headers["Authorization"] == "Bearer tk"
    assert verify(body, headers["X-Memoria-Signature"], "s3")
    assert not verify(body + b"x", headers["X-Memoria-Signature"], "s3")
    events = [e["event"] for e in EventLog(tmp_path / "demo" / "events.jsonl").read()]
    assert "webhook_sent" in events


def test_decision_also_notifies_next_gate(tmp_path, receiver):
    c = client(tmp_path, make_notifier(receiver.url))
    c.post("/api/runs", json={"slug": "demo", "tema": "Tema", "chapters": 1})
    c.post("/api/runs/demo/run")
    c.post("/api/runs/demo/approve")
    assert [json.loads(b)["gate"]["stage"] for _, b in receiver.got] == ["pauta", "fatos"]


def test_unreachable_receiver_does_not_break_the_job(tmp_path):
    dead = Receiver()
    url = dead.url
    dead.close()  # porta que ninguém atende
    c = client(tmp_path, make_notifier(url))
    c.post("/api/runs", json={"slug": "demo", "tema": "Tema", "chapters": 1})
    assert c.post("/api/runs/demo/run").status_code == 202
    assert c.get("/api/runs/demo").json()["job"]["state"] == "done"
    events = [e["event"] for e in EventLog(tmp_path / "demo" / "events.jsonl").read()]
    assert "webhook_failed" in events


def test_url_is_validated_and_comes_only_from_env(monkeypatch):
    with pytest.raises(ValueError):
        make_notifier("file:///etc/passwd")
    monkeypatch.delenv("MEMORIA_WEBHOOK_URL", raising=False)
    assert notifier_from_env() is None
    monkeypatch.setenv("MEMORIA_WEBHOOK_URL", "https://exemplo.invalid/hook")
    assert notifier_from_env() is not None


def test_signature_is_stable():
    assert sign(b"{}", "k") == sign(b"{}", "k") and sign(b"{}", "k") != sign(b"{}", "outra")


@pytest.mark.parametrize("name", ["novo-video", "aviso-portao"])
def test_n8n_workflows_are_wired_and_call_real_routes(name):
    wf = json.loads((N8N / f"{name}.json").read_text(encoding="utf-8"))
    names = {n["name"] for n in wf["nodes"]}
    assert len(names) == len(wf["nodes"])
    for src, outs in wf["connections"].items():
        assert src in names
        assert all(t["node"] in names for branch in outs["main"] for t in branch)
    urls = [n["parameters"]["url"] for n in wf["nodes"] if n["type"].endswith("httpRequest")]
    routes = {r.path for r in client_routes()}
    for u in urls:
        path = "/api/runs" + ("/{slug}/run" if "/run" in u.split("/api/runs", 1)[1] else "")
        assert path in routes, u


def test_n8n_import_script_matches_ids_in_the_flows():
    script = (N8N / "importar.sh").read_text(encoding="utf-8")
    for name in ("novo-video", "aviso-portao"):
        wf = json.loads((N8N / f"{name}.json").read_text(encoding="utf-8"))
        assert f"{name}:{wf['id']}" in script
        for node in wf["nodes"]:
            for cred in node.get("credentials", {}).values():
                assert f'"id": "{cred["id"]}", "name": "{cred["name"]}"' in script


def client_routes():
    import tempfile

    return create_app(tempfile.mkdtemp(), stub_registry).routes
