"""Demonstração de ponta a ponta, offline e sem custo: nenhuma chave, nenhuma chamada de rede.

Os agentes (fatos, roteiro, cenas) respondem com texto roteirizado, mas passam pelos MESMOS validadores e pelo
mesmo grafo LangGraph de uma execução real; o compilador gera o projeto HyperFrames de verdade. Os demais estágios
usam adaptadores de mentira. Os portões são aprovados automaticamente só para a demonstração.

    python examples/offline_demo.py [pasta-de-saida]

O tema ("Viação Exemplo") é inventado, o mesmo conjunto usado na avaliação por mutação (`memoria-pipeline eval`).
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from memoria_pipeline.demo import prepare_video, scripted_registry
from memoria_pipeline.metrics import report_markdown, video_metrics
from memoria_pipeline.runner import Runner


def main(out: Path) -> int:
    slug = "viacao-exemplo"
    run_dir = Runner.init(out, slug, "Viação Exemplo (tema inventado)", ["01"])
    video = run_dir / "video"  # pasta de trabalho do vídeo (estado e checkpoint ficam em run_dir)
    prepare_video(video)
    runner = Runner(run_dir, scripted_registry())
    try:
        outcome, gates = runner.run(), 0
        while outcome.kind == "gate":
            g = outcome.gate or {}
            gates += 1
            print(f"portão {gates}: {g.get('stage')} {g.get('item') or ''} -> aprovado (demonstração)")
            outcome = runner.decide(True)
        print(f"\nresultado: {outcome.kind}" + (f" — {outcome.failed}" if outcome.failed else ""))
        st = runner.state()
        for stage in st.order:
            print(f"  {st.status_of(stage).value:10} {stage}")
    finally:
        runner.close()
    print("\n" + report_markdown([video_metrics(run_dir)]))
    print("(custo: tokens estimados do texto roteirizado; não houve chamada paga)")
    print(f"\ntítulo: {(video / 'titulo.txt').read_text(encoding='utf-8').strip()}")
    print(f"projeto HyperFrames: {video / 'capitulos' / '01' / 'composicao' / 'index.html'}")
    return 0 if outcome.kind == "finished" else 1


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="memoria-demo-"))
    sys.exit(main(target))
