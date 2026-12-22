# memoria-pipeline

Pipeline de produção de vídeo com **agentes de IA, etapas determinísticas e portões de aprovação humana**, orquestrado com
[LangGraph](https://github.com/langchain-ai/langgraph).

Nasceu da produção real de um canal de documentários curtos (31 vídeos feitos à mão, com um assistente de código
orquestrando scripts soltos). O projeto transforma esse fluxo em um sistema com estado, retomada, validação e métricas.

> **Status: Fase 2 de 6 (núcleo executável).** Estágios com agente de IA chegam na Fase 3. Veja o [plano](docs/plano.md).

## Princípios

- **Humano no circuito.** Cada entrega relevante termina em um portão: aprovar, ou rejeitar com uma nota que volta
  para o agente na próxima tentativa. Não há publicação automática.
- **LLM só onde decide ou escreve.** Corte de áudio, render, normalização de volume e checagens são código. Saída de
  agente passa por schema e validadores determinísticos antes de chegar ao humano.
- **Estado explícito e retomável.** Cada estágio tem status, tentativas, artefatos, custo e tempo. Refazer um estágio
  invalida os seguintes.
- **Provedores atrás de interface.** TTS, imagem e pesquisa são trocáveis. Automação de navegador sobre serviços de
  terceiros fica fora do repositório.
- **Medido, não declarado.** A Fase 5 mede taxa de aprovação na primeira passada, edições por portão, custo e tempo por
  vídeo.

## Uso (demonstração sem custo)

```bash
memoria-pipeline init demo --tema "Tema de teste" --chapters 2
memoria-pipeline run demo --stub          # roda até o primeiro portão e para
memoria-pipeline reject demo --stub --note "escolher outro tema"   # a nota volta ao estágio
memoria-pipeline approve demo --stub      # segue até o próximo portão
memoria-pipeline status demo              # status, tentativas e custo por estágio
memoria-pipeline events demo              # log de eventos (JSONL)
```

Cada comando é um processo novo: o estado fica em `runs/<slug>/state.yaml` e a posição no grafo num checkpoint
SQLite, então dá para fechar o terminal num portão e voltar no dia seguinte. Sem `--stub`, os estágios sem adaptador
viram **passos manuais** (o grafo para e pede que você faça e aprove, como no fluxo original). Com
`MEMORIA_LEGACY_DIR` apontando para o pipeline original, os estágios determinísticos rodam os scripts de lá.

## O que já existe

| | |
|---|---|
| [`stages.py`](src/memoria_pipeline/stages.py) | Grafo declarativo de 19 estágios (tipo, entradas, saídas, portão, validadores) |
| [`state.py`](src/memoria_pipeline/state.py) | Máquina de estados por estágio e por capítulo, notas de rejeição, custo, persistência |
| [`graph.py`](src/memoria_pipeline/graph.py) | Grafo LangGraph gerado dos estágios: um nó por estágio e capítulo, `interrupt()` nos portões, laço de rejeição |
| [`adapters.py`](src/memoria_pipeline/adapters.py) | Adaptadores: subprocesso (scripts existentes), stub, passo manual |
| [`runner.py`](src/memoria_pipeline/runner.py), [`cli.py`](src/memoria_pipeline/cli.py) | Execução retomável e linha de comando |
| [`events.py`](src/memoria_pipeline/events.py) | Log de eventos por execução (base das métricas da Fase 5) |
| [`legacy.py`](src/memoria_pipeline/legacy.py) | Importador tolerante dos `video.yaml` antigos (texto livre, YAML quebrado) |
| [`docs/`](docs) | Estágios, fronteira de publicação, manifesto de extração e relatório de importação |

## Rodar os testes

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"   # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m pytest
```

## Licença

MIT.
