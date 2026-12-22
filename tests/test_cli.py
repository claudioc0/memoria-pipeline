from memoria_pipeline.cli import main
from memoria_pipeline.state import VideoState


def test_cli_init_run_reject_approve_status(tmp_path, capsys):
    base = ["--runs-dir", str(tmp_path)]
    assert main([*base, "init", "demo", "--tema", "Tema", "--chapters", "2"]) == 0
    assert main([*base, "run", "demo", "--stub"]) == 0
    assert "Escolha do tema" in capsys.readouterr().out
    assert main([*base, "reject", "demo", "--stub", "--note", "outro tema"]) == 0
    assert main([*base, "approve", "demo", "--stub"]) == 0
    out = capsys.readouterr().out
    assert "Fatos e tese" in out  # avançou para o portão seguinte
    st = VideoState.load(tmp_path / "demo" / "state.yaml")
    assert st.stages["pauta"].attempts == 2
    assert main([*base, "status", "demo"]) == 0
    assert main([*base, "events", "demo"]) == 0


def test_cli_without_adapters_every_stage_is_manual(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("MEMORIA_LEGACY_DIR", raising=False)
    base = ["--runs-dir", str(tmp_path)]
    main([*base, "init", "demo", "--tema", "Tema"])
    main([*base, "run", "demo"])
    assert "PASSO MANUAL" in capsys.readouterr().out
