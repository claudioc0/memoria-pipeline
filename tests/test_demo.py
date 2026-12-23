import importlib.util
from pathlib import Path

DEMO = Path(__file__).resolve().parents[1] / "examples" / "offline_demo.py"


def test_offline_demo_runs_the_whole_graph(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("offline_demo", DEMO)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(tmp_path) == 0
    out = capsys.readouterr().out
    assert "resultado: finished" in out and "3/3 (100%)" in out
    chapter = tmp_path / "viacao-exemplo" / "video" / "capitulos" / "01"
    assert (chapter / "composicao" / "index.html").exists() and (chapter / "cenas.json").exists()
    assert (
        (tmp_path / "viacao-exemplo" / "video" / "titulo.txt")
        .read_text(encoding="utf-8")
        .endswith("frota?\n")
    )
