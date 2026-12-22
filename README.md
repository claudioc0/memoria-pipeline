# memoria-pipeline

Pipeline de produção de vídeo com **agentes de IA, etapas determinísticas e portões de aprovação humana**, orquestrado com
[LangGraph](https://github.com/langchain-ai/langgraph).

Nasceu da produção real de um canal de documentários curtos (31 vídeos feitos à mão, com um assistente de código
orquestrando scripts soltos). O projeto transforma esse fluxo em um sistema com estado, retomada, validação e métricas.

> **Status: Fase 1 de 6 (modelo e mapa).** O grafo executável chega na Fase 2. Veja o [plano](docs/plano.md).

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

## O que já existe

| | |
|---|---|
| [`stages.py`](src/memoria_pipeline/stages.py) | Grafo declarativo de 19 estágios (tipo, entradas, saídas, portão, validadores) |
| [`state.py`](src/memoria_pipeline/state.py) | Máquina de estados por estágio e por capítulo, notas de rejeição, custo, persistência |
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
