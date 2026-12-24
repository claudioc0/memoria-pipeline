from pathlib import Path

import pytest

from memoria_pipeline.adapters import StageContext, StageResult, SubprocessAdapter, stub_registry
from memoria_pipeline.events import EventLog
from memoria_pipeline.graph import check_plan, execution_plan
from memoria_pipeline.runner import Runner
from memoria_pipeline.state import Cost, Status


def make_run(tmp_path: Path, registry, chapters=("01", "02")) -> Runner:
    run_dir = Runner.init(tmp_path, "demo", "Tema de teste", list(chapters))
    return Runner(run_dir, registry)


def drive(runner: Runner, max_gates: int = 60) -> list[tuple[str, str | None]]:
    """Aprova todos os portões até o fim; devolve a ordem em que apareceram."""
    seen = []
    out = runner.run()
    while out.kind == "gate" and len(seen) < max_gates:
        seen.append((out.gate["stage"], out.gate["item"]))
        out = runner.decide(True)
    assert out.kind == "finished", out
    return seen


def test_plan_runs_blocks_chapter_by_chapter_and_respects_dependencies():
    plan = execution_plan(["01", "02"])
    check_plan(plan)
    assert plan.index(("render", "01")) < plan.index(("cenas", "02"))
    assert plan.index(("capitulo_gate", "01")) < plan.index(("render", "01"))
    assert plan.index(("render", "02")) < plan.index(("final", None))


def test_full_run_with_stubs_stops_at_every_gate(tmp_path):
    r = make_run(tmp_path, stub_registry())
    gates = drive(r)
    stages = [g[0] for g in gates]
    assert stages[0] == "pauta" and stages[-1] == "divulgacao"
    assert stages.index("publicacao") < stages.index("divulgacao")  # ambos os portões de publicação existem
    assert ("capitulo_gate", "01") in gates and ("capitulo_gate", "02") in gates
    st = r.state()
    assert all(st.is_complete(s) for s in st.order)
    assert (tmp_path / "demo" / "video" / "stubs" / "render-02.txt").exists()
    kinds = {e["event"] for e in EventLog(tmp_path / "demo" / "events.jsonl").read()}
    assert {"stage_started", "stage_finished", "gate_decision"} <= kinds
    r.close()


def test_rejection_feeds_the_note_back_to_the_next_attempt(tmp_path):
    seen: list[list[str]] = []

    def roteiro(ctx: StageContext) -> StageResult:
        seen.append(list(ctx.feedback))
        return StageResult(note=f"tentativa {len(seen)}")

    reg = {**stub_registry(), "roteiro": roteiro}
    r = make_run(tmp_path, reg)
    out = r.run()
    while out.gate["stage"] != "roteiro":
        out = r.decide(True)
    out = r.decide(False, "abrir em cena concreta")
    assert out.kind == "gate" and out.gate["stage"] == "roteiro"  # voltou ao mesmo portão
    assert seen == [[], ["abrir em cena concreta"]]
    out = r.decide(True)
    assert r.state().status_of("roteiro") == Status.APPROVED
    assert r.state().stages["roteiro"].attempts == 2
    r.close()


def test_failure_stops_the_run_and_retry_continues(tmp_path):
    calls = {"n": 0}

    def narracao(ctx: StageContext) -> StageResult:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("cota do TTS esgotada")
        return StageResult()

    r = make_run(tmp_path, {**stub_registry(), "narracao": narracao})
    out = r.run()
    while out.kind == "gate":
        out = r.decide(True)
    assert out.kind == "failed" and "cota do TTS" in out.failed
    assert r.state().status_of("narracao") == Status.FAILED
    out = r.run()  # nova tentativa
    assert out.kind == "gate" and out.gate["stage"] == "narracao_qa"
    r.close()


def test_state_survives_process_restart(tmp_path):
    r = make_run(tmp_path, stub_registry())
    out = r.run()
    first = out.gate["stage"]
    r.close()
    again = Runner(tmp_path / "demo", stub_registry())  # outro processo, mesma pasta
    assert again.pending_gate()["stage"] == first
    out = again.decide(True)
    assert out.gate["stage"] != first
    again.close()


def test_stage_without_adapter_becomes_a_manual_gate(tmp_path):
    reg = stub_registry()
    del reg["dossie"]
    r = make_run(tmp_path, reg)
    out = r.run()
    while out.gate["stage"] != "dossie":
        out = r.decide(True)
    assert out.gate["gate"] == "manual"
    r.close()


def test_decide_without_pending_gate_is_an_error(tmp_path):
    r = make_run(tmp_path, stub_registry())
    with pytest.raises(RuntimeError):
        r.decide(True)
    r.close()


def test_subprocess_adapter_runs_commands_and_collects_artifacts(tmp_path):
    import sys

    from memoria_pipeline.stages import BY_ID

    code = "import pathlib; pathlib.Path('saida-{item}.txt').write_text('ok')"
    ad = SubprocessAdapter([[sys.executable, "-c", code.format(item="{item}")]], tmp_path, ["saida-*.txt"])
    ctx = StageContext(BY_ID["render"], "01", "demo", tmp_path / "video")
    res = ad(ctx)
    assert res.artifacts == ["saida-01.txt"]
    bad = SubprocessAdapter([[sys.executable, "-c", "raise SystemExit(3)"]], tmp_path)
    with pytest.raises(RuntimeError, match="saiu com 3"):
        bad(ctx)


def test_model_time_is_not_counted_twice(tmp_path):
    """O adaptador informa os segundos das chamadas ao modelo, que já estão dentro do tempo do estágio."""
    registry = {**stub_registry(), "pauta": lambda ctx: StageResult(cost=Cost(output_tokens=7, seconds=500))}
    r = make_run(tmp_path, registry)
    r.run()
    cost = r.state().stages["pauta"].cost
    assert cost.output_tokens == 7
    assert cost.seconds < 100
