import json
from datetime import UTC, datetime

from memoria_pipeline import evals
from memoria_pipeline.cli import main
from memoria_pipeline.metrics import agent_attempts, report_markdown, video_metrics
from memoria_pipeline.state import Cost, Status, VideoState


def test_clean_set_has_no_false_alarms_and_every_mutation_is_caught():
    rep = evals.run_eval()
    assert rep.clean_errors == []
    missed = [r["id"] for r in rep.results if not r["detectada"]]
    assert missed == []
    assert rep.total >= 20 and rep.ok


def test_eval_detects_a_loosened_validator(monkeypatch):
    # Se um validador deixar de funcionar, a avaliação precisa acusar: simulamos validando sempre "ok".
    monkeypatch.setattr(evals, "validate_titulo", lambda *a, **k: [])
    rep = evals.run_eval()
    assert not rep.ok and any(not r["detectada"] and r["estagio"] == "titulo" for r in rep.results)


def test_invalid_mutation_is_reported_not_silently_ignored():
    bad = evals.Mutation("x", "roteiro", "fatos", "?", evals._rep("roteiro", "texto que não existe", "y"))
    try:
        evals.run_eval((bad,))
    except AssertionError as exc:
        assert "mutação inválida" in str(exc)
    else:
        raise AssertionError("deveria falhar")


def make_run(tmp_path, decisions):
    st = VideoState.new("demo", "Demo", ["fatos", "roteiro", "cenas"])
    st.stages["fatos"].cost = Cost(input_tokens=1000, output_tokens=500, usd=0.6, seconds=60)
    st.stages["roteiro"].cost = Cost(usd=0.4, seconds=40)
    st.stages["cenas"].items["01"] = type(st.stages["cenas"])()
    st.stages["cenas"].items["01"].cost = Cost(usd=0.15, seconds=49)
    st.stages["cenas"].items["01"].status = Status.FAILED
    from memoria_pipeline.state import GateDecision

    st.decisions = [GateDecision(stage=s, item=i, decision=d, at=datetime.now(UTC)) for s, i, d in decisions]
    run = tmp_path / "demo"
    st.save(run / "state.yaml")
    (run / "fatos.validacao.json").write_text(json.dumps({"tentativas": [{}, {}]}), encoding="utf-8")
    (run / "roteiro.validacao.json").write_text(
        json.dumps({"tentativas": [{}], "palavras": 9}), encoding="utf-8"
    )
    (run / "lixo.validacao.json").write_text("{não é json", encoding="utf-8")
    return run


def test_video_metrics_gates_cost_and_agent_attempts(tmp_path):
    run = make_run(
        tmp_path,
        [
            ("roteiro", None, Status.APPROVED),  # aprovado de primeira
            ("fatos", None, Status.REJECTED),
            ("fatos", None, Status.APPROVED),  # precisou de uma rodada
            ("cenas", "01", Status.REJECTED),
        ],
    )
    m = video_metrics(run)
    assert (m.gates, m.first_pass, m.rejections) == (3, 1, 2)
    assert round(m.usd, 2) == 1.15 and m.input_tokens == 1000 and m.failures == 1
    assert (m.agent_runs, m.agent_first_try, m.agent_attempts) == (2, 1, 3)
    assert agent_attempts(run) == [2, 1]
    md = report_markdown([m, m])
    assert "demo" in md and "total (2)" in md and "1/3 (33%)" in md


def test_no_data_means_dash_not_zero(tmp_path):
    st = VideoState.new("vazio", "V", ["fatos"])
    st.save(tmp_path / "vazio" / "state.yaml")
    m = video_metrics(tmp_path / "vazio")
    assert m.first_pass_rate is None and m.agent_first_try_rate is None
    assert "| — | 0 | — | 0 |" in report_markdown([m])


def test_cli_report_and_eval(tmp_path, capsys):
    make_run(tmp_path, [("roteiro", None, Status.APPROVED)])
    assert main(["--runs-dir", str(tmp_path), "report"]) == 0
    assert "demo" in capsys.readouterr().out
    assert main(["--runs-dir", str(tmp_path / "nada"), "report"]) == 1
    assert main(["eval"]) == 0
    assert "falhas detectadas" in capsys.readouterr().out


def test_slug_cannot_escape_runs_dir(tmp_path):
    import pytest

    from memoria_pipeline.runner import run_dir_for

    assert run_dir_for(tmp_path, "meu-video_01").parent == tmp_path.resolve()
    for bad in ("../fora", "a/b", "..", "", "a b", "x" * 65, "c:evil"):
        with pytest.raises(ValueError):
            run_dir_for(tmp_path, bad)
