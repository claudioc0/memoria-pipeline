# Plano: pipeline do Memória S.A. como projeto de portfólio (AI engineering)

Criado em 22/12/2026. Decisões do usuário: o fluxo continua com aprovação humana em cada portão; repositório **público**; orquestração com **LangGraph**.

## Ponto de partida
Hoje o orquestrador é o Claude Code lendo a skill `/video-dark` (26 KB de prosa) e o estado vive em `video.yaml`. Existem 39 scripts em `tools/` e 31 vídeos produzidos. Falta um orquestrador em código, que rode sem o Claude Code aberto: estágios tipados, portões de aprovação, avaliação e custo por vídeo.

## Arquitetura alvo
- **Grafo de estágios:** pauta → pesquisa → roteiro → narração → imagens → trilha → cenas → render → final → miniaturas → Short.
- **Portões humanos:** aprovar ou rejeitar com nota; o estágio roda de novo com a nota (LangGraph `interrupt`).
- **Estado:** artefatos versionados por vídeo, retomada idempotente, trace por estágio com tokens, custo e tempo.
- **Provedores atrás de interface:** Claude para texto e visão; TTS e imagem trocáveis.
- **Parte determinística em código:** ffmpeg, HyperFrames, corte de silêncio, loudnorm, validadores.
- **Onde o LLM entra:** síntese da pesquisa em `fatos.md` com fonte por afirmação; roteiro com validadores (palavras, pausas, grafias do TTS, `proibidos.md`); cenas; crítico visual dos quadros; ideias de título e miniatura.
- **Decisão central:** o `corpo.py` de cada capítulo hoje é escrito à mão. Vira uma especificação declarativa de cenas (JSON validado por schema), gerada pelo LLM e compilada de forma determinística para HyperFrames.

## Fases

| Fase | Entrega | Prazo* |
|---|---|---|
| 1. Mapa | Inventário dos estágios (entradas e saídas), schema do estado, repositório novo sem segredos, leads, música e fotos com direito | 2–3 dias |
| 2. Núcleo | CLI `run/approve/resume`, estágios existentes como adaptadores, estado e retomada | 1 semana |
| 3. Estágios com agente | Pesquisa→fatos, roteiro com validadores, cenas por spec declarativa | 1–2 semanas |
| 4. Crítico e correção | `hyperframes check` e contact sheet lidos por visão, até 3 correções automáticas antes de chamar o humano | 3–4 dias |
| 5. Avaliação e observabilidade | Conjunto de referência dos 31 vídeos, juiz calibrado com aprovações e rejeições, traces, custo por vídeo, CI de regressão | 1 semana |
| 6. Embalagem | Testes, GitHub Actions, README com diagrama, demo de 2–3 min, execução de exemplo com tema de domínio público | 3–4 dias |

*Ritmo parcial. MVP (fases 1–2 e um estágio com agente) em cerca de 1 semana.

## Escolhas
- LangGraph (grafo, checkpoint, `interrupt`) com a SDK da Anthropic.
- Robô do Gemini e Flow via navegador ficam fora do repositório público (frágeis, risco de termos de uso). O portfólio usa API de imagem atrás da interface; o robô fica como adaptador privado.
- Números do currículo vêm da Fase 5 (aprovação na primeira passada por portão, edições por portão, custo e tempo por vídeo, medidos nos 31 vídeos). Nada de chute.
- Sem publicação automática **pública** no YouTube. Desde a integração da Fase 6 o pipeline envia só como **privado**, depois de um portão humano; tornar público continua manual. O README apresenta a ferramenta como assistente editorial com humano no circuito.

## Riscos
- Vídeos antigos não têm traces: a avaliação usa só artefatos finais e histórico de aprovações.
- Render do HyperFrames é pesado (~3 s por segundo de vídeo): o CI testa com vídeo curto.
- Repositório público não pode ter dados de clientes ou de prospecção, chaves, trilhas do acervo nem fotos sem licença.
