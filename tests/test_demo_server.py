import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from memoria_pipeline.cli import main
from memoria_pipeline.demo import SLUG, DemoServer, Limits

RUN = f"/api/runs/{SLUG}"


def server(tmp_path, clock=lambda: 0.0, **limits):
    return DemoServer(tmp_path, Limits(**limits), clock, background=False)


def visitor(app):
    c = TestClient(app)
    c.first = c.get("/api/runs")
    return c


def test_visitor_walks_the_whole_graph_and_sees_the_validator_work(tmp_path):
    c = visitor(server(tmp_path))
    assert [r["slug"] for r in c.first.json()] == [SLUG]
    c.post(f"{RUN}/run")
    seen = []
    for _ in range(40):
        gate = c.get(RUN).json()["gate"]
        if gate is None:
            break
        seen.append(gate["stage"])
        if gate["stage"] == "fatos":
            f = c.get(f"{RUN}/files", params={"path": "pesquisa/fatos.validacao.json"}).json()["text"]
            assert [bool(a) for a in json.loads(f)["tentativas"]] and len(json.loads(f)["tentativas"]) == 2
            assert "40 milhões" in f
        assert c.post(f"{RUN}/approve").status_code == 202
    run = c.get(RUN).json()
    assert run["job"]["outcome"]["kind"] == "finished" and "roteiro" in seen
    assert run["cost"]["usd"] == 0


def test_visitors_are_isolated_and_cookie_is_protected(tmp_path):
    app = server(tmp_path)
    a, b = visitor(app), visitor(app)
    a.post(f"{RUN}/run")
    a.post(f"{RUN}/reject", json={"note": "nota-secreta"})
    assert a.get(RUN).json()["gate"] and b.get(RUN).json()["gate"] is None
    assert "nota-secreta" not in b.get(f"{RUN}/events").text
    cookie = a.first.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" not in cookie
    https = TestClient(app).get("/api/runs", headers={"x-forwarded-proto": "https"})
    assert "Secure" in https.headers["set-cookie"]


def test_page_health_and_info_do_not_create_sessions(tmp_path):
    app = server(tmp_path)
    c = TestClient(app)
    assert c.get("/healthz").status_code == 200 and "Demonstração" in c.get("/").text
    assert c.get("/api/info").json() == {"demo": True} and c.get("/api/report").json() == []
    assert not app._sessions and not c.cookies
    assert c.get(RUN).status_code == 410 and c.post(f"{RUN}/run").status_code == 410


def test_no_new_runs_and_request_limits(tmp_path):
    c = visitor(server(tmp_path, actions=2, body_bytes=100))
    assert c.post("/api/runs", json={"slug": "x", "tema": "y"}).status_code == 403
    assert c.post(f"{RUN}/reject", json={"note": "a" * 200}).status_code == 413
    assert c.post(f"{RUN}/run", content=iter([b"{}"])).status_code == 411
    assert c.post(f"{RUN}/run").status_code == 202
    assert c.post(f"{RUN}/approve").status_code == 429


def test_full_house_refuses_newcomers_until_someone_goes_idle(tmp_path):
    now = [0.0]
    app = server(tmp_path, clock=lambda: now[0], sessions=1, idle_seconds=100)
    first = visitor(app)
    assert visitor(app).first.status_code == 503 and first.get(RUN).status_code == 200
    now[0] = 101.0
    assert visitor(app).first.status_code == 200
    assert first.get(RUN).status_code == 410
    assert len([p for p in tmp_path.iterdir() if p.is_dir()]) == 1  # a pasta antiga foi apagada


def test_new_sessions_per_minute(tmp_path):
    app = server(tmp_path, new_per_minute=1)
    assert visitor(app).first.status_code == 200 and visitor(app).first.status_code == 503


@pytest.mark.parametrize("flag", (["--agents", "gemini"], ["--youtube-live"], ["--images", "gemini"]))
def test_demo_refuses_anything_that_costs_or_publishes(flag, capsys):
    assert main(["serve", "--demo", *flag]) == 1
    assert "recusado" in capsys.readouterr().out
