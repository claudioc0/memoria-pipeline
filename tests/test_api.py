import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient

from memoria_pipeline.adapters import stub_registry
from memoria_pipeline.api import Jobs, create_app
from memoria_pipeline.cli import main


def make_client(tmp_path, token=None, registry=stub_registry):
    return TestClient(create_app(tmp_path, registry, token=token, background=False))


def new_run(client, slug="demo", chapters=2, headers=None):
    return client.post(
        "/api/runs", json={"slug": slug, "tema": "Tema", "chapters": chapters}, headers=headers or {}
    )


def test_full_gate_cycle_over_http(tmp_path):
    c = make_client(tmp_path)
    assert c.get("/healthz").json() == {"status": "ok"}
    assert new_run(c).status_code == 201
    assert c.get("/api/runs").json()[0]["slug"] == "demo"

    assert c.post("/api/runs/demo/run").status_code == 202
    run = c.get("/api/runs/demo").json()
    assert run["gate"]["stage"] == "pauta" and run["gate"]["gate"] == "approval"
    assert run["job"]["state"] == "done" and run["job"]["outcome"]["kind"] == "gate"

    assert c.post("/api/runs/demo/reject", json={"note": "outro tema"}).status_code == 202
    assert c.get("/api/runs/demo").json()["stages"][0]["attempts"] == 2  # refeito após a rejeição
    assert c.post("/api/runs/demo/approve").status_code == 202
    run = c.get("/api/runs/demo").json()
    assert run["gate"]["stage"] != "pauta"  # avançou para o portão seguinte

    events = c.get("/api/runs/demo/events").json()
    assert {"stage_started", "gate_decision"} <= {e["event"] for e in events}
    rep = c.get("/api/report").json()
    assert rep[0]["slug"] == "demo" and rep[0]["gates"] >= 1


def test_http_and_cli_share_the_same_state(tmp_path, capsys):
    c = make_client(tmp_path)
    new_run(c)
    c.post("/api/runs/demo/run")
    assert main(["--runs-dir", str(tmp_path), "approve", "demo", "--stub"]) == 0
    assert c.get("/api/runs/demo").json()["gate"]["stage"] != "pauta"


def test_rejections_need_a_note_and_a_pending_gate(tmp_path):
    c = make_client(tmp_path)
    new_run(c)
    assert c.post("/api/runs/demo/approve").status_code == 409  # nada pendente ainda
    c.post("/api/runs/demo/run")
    assert c.post("/api/runs/demo/reject", json={"note": "  "}).status_code == 422


def test_validation_and_not_found(tmp_path):
    c = make_client(tmp_path)
    assert new_run(c, slug="../fora").status_code == 400
    assert new_run(c, chapters=0).status_code == 422
    assert new_run(c).status_code == 201
    assert new_run(c).status_code == 409  # já existe
    assert c.get("/api/runs/inexistente").status_code == 404
    assert c.get("/api/runs/..%2Fx").status_code in (400, 404)


def test_token_is_enforced(tmp_path):
    c = make_client(tmp_path, token="segredo")
    assert c.get("/healthz").status_code == 200 and c.get("/").status_code == 200  # página e saúde abertas
    assert c.get("/api/runs").status_code == 401
    assert c.get("/api/runs", headers={"Authorization": "Bearer errado"}).status_code == 401
    ok = {"Authorization": "Bearer segredo"}
    assert c.get("/api/runs", headers=ok).status_code == 200
    assert new_run(c, headers=ok).status_code == 201


def test_files_stay_inside_the_video_folder(tmp_path):
    c = make_client(tmp_path)
    new_run(c)
    video = tmp_path / "demo" / "video"
    video.mkdir(parents=True)
    (video / "nota.md").write_text("olá", encoding="utf-8")
    (video / "binario.bin").write_bytes(b"x")
    (tmp_path / "demo" / "segredo.md").write_text("fora da pasta do vídeo", encoding="utf-8")

    assert c.get("/api/runs/demo/files", params={"path": "nota.md"}).json()["text"] == "olá"
    assert c.get("/api/runs/demo/files", params={"path": "../segredo.md"}).status_code == 404
    assert c.get("/api/runs/demo/files", params={"path": "binario.bin"}).status_code == 415
    assert c.get("/api/runs/demo/files", params={"path": "nao-existe.md"}).status_code == 404


def test_second_job_is_refused_while_one_is_running():
    jobs = Jobs(background=True)
    import threading

    release = threading.Event()
    jobs.start("a", "run", lambda: (release.wait(2), None)[1])  # type: ignore[arg-type,return-value]
    with pytest.raises(Exception) as err:
        jobs.start("a", "run", lambda: None)  # type: ignore[arg-type,return-value]
    assert "409" in str(getattr(err.value, "status_code", ""))
    release.set()


def test_unexpected_errors_become_job_errors(tmp_path):
    def boom():
        raise RuntimeError("sem chave")

    jobs = Jobs(background=False)
    out = jobs.start("a", "run", boom)
    assert out["state"] == "error" and "sem chave" in out["error"]


def test_serve_refuses_public_bind_without_token(monkeypatch, capsys):
    monkeypatch.delenv("MEMORIA_API_TOKEN", raising=False)
    assert main(["serve", "--host", "0.0.0.0", "--stub"]) == 1
    assert "MEMORIA_API_TOKEN" in capsys.readouterr().out
