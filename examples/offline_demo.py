"""Demonstração de ponta a ponta, offline e sem custo: nenhuma chave, nenhuma chamada de rede.

Os agentes (fatos, roteiro, cenas) respondem com texto roteirizado, mas passam pelos MESMOS validadores e pelo
mesmo grafo LangGraph de uma execução real; o compilador gera o projeto HyperFrames de verdade. Os demais estágios
usam adaptadores de mentira. Os portões são aprovados automaticamente só para a demonstração.

    python examples/offline_demo.py [pasta-de-saida]

O tema ("Viação Exemplo") é inventado, o mesmo conjunto usado na avaliação por mutação (`memoria-pipeline eval`).
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from memoria_pipeline import evals
from memoria_pipeline.adapters import stub_registry
from memoria_pipeline.agents import CenasAgent, FatosAgent, MontagemAdapter, RoteiroAgent
from memoria_pipeline.llm import FakeProvider
from memoria_pipeline.metrics import report_markdown, video_metrics
from memoria_pipeline.runner import Runner
from memoria_pipeline.validators import FatosRules

PIXEL = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fe"
    "dccc59e70000000049454e44ae426082"
)


def scripted_provider() -> FakeProvider:
    """Uma resposta por estágio de agente, na ordem em que o grafo os chama (fatos, roteiro, cenas)."""
    fatos = f"<fatos>\n{evals.FATOS}\n</fatos>"
    roteiro = f"<titulo>{evals.TITULO}</titulo>\n<roteiro>\n{evals.ROTEIRO}\n</roteiro>"
    cenas = f"<cenas>{json.dumps(evals.cenas())}</cenas>"
    return FakeProvider([fatos, roteiro, cenas])


def main(out: Path) -> int:
    slug = "viacao-exemplo"
    run_dir = Runner.init(out, slug, "Viação Exemplo (tema inventado)", ["01"])
    video = run_dir / "video"  # pasta de trabalho do vídeo (estado e checkpoint ficam em run_dir)
    (video / "pesquisa").mkdir(parents=True, exist_ok=True)
    (video / "pesquisa" / "dossie.md").write_text(evals.DOSSIE, encoding="utf-8")
    audio = video / "capitulos" / "01" / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    t = evals.timing()
    (audio / "timing.json").write_text(
        json.dumps(
            {"duracao": t.duracao, "palavras": [w.model_dump() for w in t.palavras]}, ensure_ascii=False
        ),
        encoding="utf-8",
    )

    # Imagens de mentira (PNG de 1 pixel): o manifesto é o que o agente de cenas e os validadores enxergam.
    images = video / "imagens"
    images.mkdir(parents=True, exist_ok=True)
    for a in evals.ASSETS.values():
        (images / a.file).write_bytes(PIXEL)
    (images / "manifest.json").write_text(
        json.dumps(
            [{"id": a.id, "kind": a.kind, "file": a.file, "credit": a.credit} for a in evals.ASSETS.values()],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    registry = stub_registry()
    provider = scripted_provider()
    # Regras de tamanho reduzidas: o roteiro de exemplo tem 1 minuto, não 15. Os validadores são os mesmos.
    registry.update(
        {
            "fatos": FatosAgent(provider, FatosRules(min_facts=3)),
            "roteiro": RoteiroAgent(provider, evals.ROTEIRO_RULES),
            "cenas": CenasAgent(provider),
            "montagem": MontagemAdapter(),
        }
    )
    runner = Runner(run_dir, registry)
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
