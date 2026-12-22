# Fronteira de publicação

Este repositório é público. A regra: **código, schemas e documentação entram; credenciais, dados pessoais,
dados de terceiros e mídia sem licença nunca entram.**

## Entra
- Código do orquestrador, dos estágios e dos validadores.
- Schemas (estado, spec de cenas) e testes com fixtures sintéticas.
- Documentação, diagramas, relatórios de avaliação agregados (números, sem conteúdo do canal).
- Exemplo de ponta a ponta com tema e mídia de **domínio público** ou licença aberta, com crédito.

## Não entra
Lista completa em [`extraction-manifest.yaml`](extraction-manifest.yaml) (`nao_vai_para_o_repositorio`). Em resumo:
chaves e tokens, perfis de navegador, acervo de música de terceiros, fotos e ilustrações dos vídeos, dados de
desempenho do canal, listas de concorrentes, qualquer dado de prospecção de clientes.

## Termos de serviço
Automação de interface web de serviços de terceiros (robô de navegador para gerar imagens) não é publicada. O
repositório define uma interface `ImageProvider` e usa APIs oficiais.

## Antes de cada push
1. Varredura de segredos (padrões de chave de API e tokens) sobre todo o histórico, não só o commit novo.
2. Conferir que `git ls-files` não lista mídia (`.mp4`, `.wav`, `.mp3`, `.jpg` fora de `tests/fixtures`).
3. Conferir autor e e-mail dos commits (usar o e-mail de privacidade do GitHub).
4. Primeiro push só depois de revisão manual.

## Posicionamento
A ferramenta é um assistente editorial com humano no circuito. Não publica sozinha e não gera lotes de conteúdo
repetitivo; o exemplo do README usa um tema histórico documentado com fontes citadas.
