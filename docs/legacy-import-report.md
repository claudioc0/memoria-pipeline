# Relatório de importação dos `video.yaml` originais

Rodada em 22/12/2026 sobre os arquivos do pipeline original (agregado; o conteúdo dos vídeos não é publicado).

| | |
|---|---|
| Arquivos | 30 |
| Lidos pelo YAML padrão | 19 |
| Rejeitados pelo YAML padrão | 11 (dois-pontos sem aspas em texto livre; um com caractere de controle) |
| Importados por `legacy.import_video_yaml` | **30 de 30** |

## O que o formato antigo misturava
- Status (`feito`, `aprovado`) e narrativa no mesmo campo, ex.: `"24/11: final pronto, 16:14, aguarda publicar"`.
- Anotações como comentário no fim da linha (o YAML descarta; o importador as recupera como nota).
- Um arquivo corrompido: uma quebra de linha virou caractere de controle e a chave `narracao` se perdeu. A linha
  órfã é ignorada e o resto é aproveitado.

## Decisão de modelo
No schema novo o **status é um enum** (`pending`, `running`, `awaiting_approval`, `approved`, `rejected`, `done`,
`failed`, `skipped`) e a narrativa vai em `note`. Isso torna possíveis as métricas da Fase 5 (aprovação na primeira
passada, tentativas por portão), que o formato livre não permitia.

Limite conhecido: o histórico antigo não distingue "rejeitado e refeito" de "aprovado de primeira". O conjunto de
avaliação da Fase 5 usa só o estado final e começa a medir de verdade a partir dos vídeos rodados no sistema novo.
