# memoria-pipeline

Pipeline de produção de vídeo com **agentes de IA, etapas determinísticas e portões de aprovação humana**, orquestrado
com [LangGraph](https://github.com/langchain-ai/langgraph).

Nasceu da produção real de um canal de documentários curtos (31 vídeos feitos à mão, com um assistente de código
orquestrando scripts soltos). O projeto transforma esse fluxo em um sistema com estado, retomada, validação, métricas
e custo por execução. É um **assistente editorial com humano no circuito**: não publica nada sozinho.

**▶ [Demonstração no ar](https://memoria-pipeline-demo.onrender.com)**: aprove e rejeite portões no navegador, sem
cadastro. As respostas dos agentes são roteirizadas; o grafo e os validadores são os reais. Hospedagem gratuita: se
estiver dormindo, a primeira visita espera cerca de um minuto ([como funciona](#demonstração-pública)).

## Ideia central

Um modelo de linguagem erra de formas previsíveis: inventa citação, troca um ano, afirma lenda como fato, escreve
frase demais na tela. Aqui o modelo nunca é a única barreira. Cada estágio de agente é uma **geração seguida de
validadores em código**; os problemas voltam ao modelo como texto e ele tenta de novo (até 3 vezes) antes de chamar o
humano.

```mermaid
flowchart LR
  D[dossiê] --> F[fatos]
  F -->|"trecho literal do dossiê<br/>conferido por código"| G1{{portão}}
  G1 --> R[roteiro + título]
  R -->|"números, citações, pausas,<br/>grafias do TTS, lendas com ressalva"| G2{{portão}}
  G2 --> N[narração] --> C[cenas: spec JSON]
  C -->|"âncoras na fala, números<br/>nos fatos, créditos, schema"| M[compilador determinístico]
  M --> H[projeto HyperFrames]
  H --> K[crítico visual]
  K -->|"erros voltam ao agente<br/>(até 3 rodadas)"| C
  K --> G3{{portão do capítulo}} --> V[render e final]
```

| Estágio de agente | Entrada → saída | O que o código confere antes do humano |
|---|---|---|
| **fatos** | dossiê → `fatos.md` (com **RAG** em dossiês longos) | cada fato traz um **trecho literal** do dossiê (existe, normalizado); todo número da afirmação está no trecho; lendas ficam em `N..` e não podem virar fato |
| **roteiro** | fatos → roteiro + título | contagem de palavras, `[pausa]` por capítulo e só depois de frase inteira, grafias do TTS, citação `<!-- F01 -->` por parágrafo, números falados contra os fatos (inclusive durações derivadas), lenda só com ressalva, título em pergunta sem pressupor o não confirmado |
| **cenas** | narração com tempos + fatos + imagens → `cenas.json` | schema estrito, âncoras que existem na fala, ritmo e variedade, texto curto, número na tela existe nos fatos, foto com crédito, ilustração rotulada |
| **crítico visual** | quadros renderizados → correções | buraco de fundo sólido, quadro vazio e elemento fora da tela (por código, via `--elements`); parecer do modelo com visão sobre legibilidade e composição |

A decisão de projeto mais importante: o `corpo.py` de cada capítulo, antes escrito à mão, virou uma **especificação
declarativa de cenas** (JSON validado) que o modelo gera e um **compilador determinístico** transforma em HyperFrames
(HTML + GSAP). O modelo escolhe *o quê* e *quando*; coordenadas, fontes e animação são código.

## Provedores

`LLMProvider` é uma interface de uma função. Implementações: **Anthropic** (SDK oficial, Claude Opus 5.5 por padrão,
raciocínio adaptativo, streaming, imagens), **Gemini** (REST, ainda sem teste com chave real) e `FakeProvider` para
testes. Credenciais vêm só do ambiente (`ant auth login` ou `ANTHROPIC_API_KEY`).

## Uso

```bash
# 1. Demonstração completa, offline e sem custo (agentes roteirizados, mesmos validadores e mesmo grafo)
python examples/offline_demo.py

# 2. Controle do fluxo
memoria-pipeline init demo --tema "Tema de teste" --chapters 2
memoria-pipeline run demo --stub                         # roda até o primeiro portão e para
memoria-pipeline reject demo --stub --note "outro tema"  # a nota volta ao estágio
memoria-pipeline approve demo --stub
memoria-pipeline status demo
memoria-pipeline events demo

# 3. Agentes reais (usa a API, gera custo)
memoria-pipeline run meu-video --agents anthropic
memoria-pipeline run meu-video --agents anthropic --visual-review   # liga o crítico visual

# 4. Medição
memoria-pipeline report    # custo, tempo, aprovação por portão, 1ª tentativa dos agentes
memoria-pipeline eval      # avaliação por mutação dos validadores e da recuperação (offline)
memoria-pipeline search roteiros/ "greve da empresa X"   # busca em arquivos .md
memoria-pipeline search roteiros/ "quem ficou com a empresa" --retriever hibrido   # extra [embeddings]
```

Cada comando é um processo novo: o estado fica em `runs/<slug>/state.yaml` e a posição no grafo num checkpoint
SQLite, então dá para fechar o terminal num portão e voltar no dia seguinte. Sem `--stub`, estágios sem adaptador
viram **passos manuais** (o grafo para e pede que você faça e aprove).

## RAG sobre o dossiê

Em dossiês longos (`rag="auto"`, a partir de 20 mil caracteres) o agente de fatos não recebe o texto inteiro. Um passo
de planejamento gera de 12 a 20 consultas, somadas aos títulos do dossiê; um **BM25** próprio (sem dependências,
com acento e radical leve para o português) recupera os trechos, que entram no prompt com marcadores `[C007 · seção]`.
O validador não muda: o trecho literal continua sendo conferido contra o dossiê completo, então a recuperação não
afrouxa a checagem de fidelidade. Cada fato sai com sua origem em `fatos.fontes.json` (trecho, posição e se foi
recuperado).

`Retriever` é uma interface de uma função, com três implementações escolhidas por `--retriever`:

- `bm25` (padrão): sem dependências, casa palavras.
- `embeddings`: modelo multilíngue aberto rodando **na CPU, sem chave e sem enviar o dossiê a terceiros** (extra
  `[embeddings]`, cerca de 220 MB baixados na primeira vez). O modelo lê só 128 tokens, então cada trecho é dividido em
  janelas curtas e vale a melhor.
- `hibrido`: funde as duas listas pela posição (reciprocal rank fusion).

O padrão é BM25 porque, nas consultas que o agente escreve, ele cobriu mais fatos
([medição](#resultados-medidos)); os outros servem para perguntas com palavras diferentes das do texto.

## API e interface web

`memoria-pipeline serve` sobe uma API HTTP (FastAPI) e uma página única para operar os portões no navegador: lista
de execuções, estágios com status, painel do portão pendente com os artefatos abertos ali mesmo (texto e imagens),
**aprovar** e **rejeitar com nota** (a nota vai para o agente na próxima tentativa). É a mesma máquina do CLI: a API
usa o `Runner` e lê o `state.yaml`, então CLI, API e interface enxergam o mesmo estado.

```bash
pip install -e ".[api]"
memoria-pipeline serve --stub                 # demonstração sem custo, em http://127.0.0.1:8000
memoria-pipeline serve --agents anthropic     # agentes reais (usa a API e gera custo)
```

| Rota | O que faz |
|---|---|
| `POST /api/runs` | cria uma execução (`slug`, `tema`, `chapters`) |
| `POST /api/runs/{slug}/run` · `/approve` · `/reject` | andam o grafo; respondem **202** e rodam em segundo plano |
| `GET /api/runs/{slug}` | estágios, portão pendente, custo e o estado do trabalho (`job`) para consulta periódica |
| `GET /api/runs/{slug}/events` · `/files?path=` | log de eventos e artefatos (só dentro de `video/`, só texto e imagem) |
| `GET /api/runs` · `/api/report` · `/healthz` | lista, métricas por execução, saúde |

Decisões de segurança: um trabalho por execução (409 se já houver); rejeitar exige nota; `MEMORIA_API_TOKEN` liga a
autenticação por `Authorization: Bearer`, e **o servidor se recusa a escutar fora do endereço local sem token**; o
slug e o caminho dos arquivos são validados contra saída da pasta; a página monta o DOM com `textContent` (nada do
que vem do agente vira HTML). A documentação interativa fica em `/api/docs`.

**Docker:** `docker build -t memoria-pipeline .` gera uma imagem com as versões do `uv.lock`, usuário sem
privilégios, volume `/data` para as execuções e `HEALTHCHECK`. O CI constrói a imagem e testa `/healthz` e a
autenticação. Para publicar numa nuvem basta apontar o serviço para a imagem, definir `MEMORIA_API_TOKEN` (e a chave
do provedor, se usar `--agents`) e montar um volume em `/data`.

### Demonstração pública

`memoria-pipeline serve --demo` (ou `MEMORIA_DEMO=1` na imagem) é o modo para um endereço aberto, sem token. As
respostas dos agentes são roteirizadas, mas passam pelo grafo, pelos portões e pelos validadores reais; o primeiro
rascunho dos fatos cita um trecho inventado, para se ver o validador reprovar e a segunda tentativa passar.

- **Sem chave e sem custo:** o modo recusa iniciar junto com agentes reais, imagens por API ou publicação.
- **Isolado:** cada visitante tem uma sessão (cookie `HttpOnly`) com pasta própria; ninguém vê as notas de ninguém.
- **Limitado:** sem criar execuções, até 40 sessões, 30 novas por minuto, 150 ações por sessão e corpo de até 16 KB;
  sessão parada há 15 minutos pode ser apagada. Quem está usando não é derrubado para dar lugar a outro.

[`render.yaml`](render.yaml) descreve o deploy no plano gratuito do [Render](https://render.com/docs/free): *New →
Blueprint*, escolher o repositório e aplicar. O plano dorme após 15 minutos sem visitas, então a primeira pode esperar
cerca de um minuto, e o disco é apagado a cada reinício, o que a demonstração não estranha. Medido em Docker com os
mesmos limites (0,1 CPU e 512 MB): 41 s para subir, 1,5 a 3 s por passo, 89 MB com 30 sessões. No ar, o percurso
completo (11 passos) levou 19 s.

## Automação com n8n

A API é o ponto de integração: o n8n chama as rotas, e o servidor avisa o n8n por **webhook de saída** quando um
trabalho termina. Dois fluxos prontos em [`integrations/n8n/`](integrations/n8n) (importar em *Workflows → Import*):

- **`novo-video.json`:** um `POST` com `{slug, tema, chapters}` cria a execução e roda até o primeiro portão.
- **`aviso-portao.json`:** recebe o aviso do pipeline (`gate_opened`, `run_finished`, `run_failed`, `job_error`) e manda
  um e-mail com o portão, os artefatos e o link da interface (`MEMORIA_PUBLIC_URL`) para aprovar ou rejeitar.

```bash
export MEMORIA_WEBHOOK_URL=http://n8n:5678/webhook/memoria-callback
export MEMORIA_WEBHOOK_TOKEN=...      # vai em Authorization: Bearer (credencial "Header Auth" do nó Webhook)
export MEMORIA_WEBHOOK_SECRET=...     # opcional: X-Memoria-Signature = sha256 HMAC do corpo
export MEMORIA_PUBLIC_URL=https://pipeline.exemplo.com
```

O endereço do webhook vem só do ambiente: quem chama a API não escolhe para onde o servidor envia dados, e só
`http(s)` é aceito. Falha de entrega vira `webhook_failed` no log de eventos e nunca derruba o trabalho. No n8n,
defina `MEMORIA_API_URL`, o token da API (credencial *Header Auth* chamada "Memoria API token") e o SMTP.

**Demonstração local, sem custo** (Docker): sobe a pipeline em `--stub`, o n8n e o [Mailpit](https://mailpit.axllent.org)
(caixa de entrada falsa, nenhum e-mail sai da máquina). Portas presas a `127.0.0.1`; os tokens ficam num `.env`
ignorado pelo git.

```bash
cd integrations/n8n
printf 'MEMORIA_API_TOKEN=%s\nMEMORIA_WEBHOOK_TOKEN=%s\n' $(openssl rand -hex 24) $(openssl rand -hex 24) > .env
docker compose up -d --build --wait
docker compose exec n8n sh importar.sh              # credenciais + os dois fluxos, já publicados
docker compose restart n8n && docker compose up -d --wait   # sobe de novo com os webhooks ativos
. ./.env && curl -X POST http://localhost:5678/webhook/memoria-novo-video \
  -H "Authorization: Bearer $MEMORIA_WEBHOOK_TOKEN" -H "Content-Type: application/json" \
  -d '{"slug": "demo-n8n", "tema": "Viação Exemplo", "chapters": 2}'
# e-mail do portão: http://localhost:8025 · aprovar ou rejeitar: http://localhost:8000 · editor: http://localhost:5678
docker compose down                                 # com -v, apaga também os dados da demonstração
```

> Testado com n8n 3.7.6: o `POST` criou a execução, parou no primeiro portão e o e-mail chegou; aprovar e rejeitar
> pela API geraram os avisos seguintes; sem token ou com token errado, 403. Não testado com um provedor SMTP real. O
> gatilho responde 200 assim que o fluxo começa: um `slug` repetido falha depois, e isso aparece só nas execuções do n8n.
> Os fluxos leem `MEMORIA_*` com `$env`, que o n8n bloqueia por padrão; o `compose.yaml` libera, o que é adequado a uma
> instância só sua, não a um n8n compartilhado.

## Publicação no YouTube

Dois estágios no fim do grafo. **`publicacao`** monta o pacote (título, descrição, vídeo, miniatura, tags) e o valida
contra os limites do YouTube *antes* do portão: título até 100 caracteres, descrição até 5 000 bytes, sem `<` nem `>`,
miniatura até 2 MB, e erro explícito se houver várias miniaturas sem escolha em `publicacao/metadados.json`. Aprovar o
portão autoriza o envio. **`youtube`** envia pela Data API v3 (envio retomável em blocos de 8 MiB, que continua de onde
parou se a conexão cair) e define a miniatura.

O **título** vem, nesta ordem, de `publicacao/metadados.json` (`titulo`), `titulo.txt` (o que o agente de roteiro
escreve), do estado importado de um `video.yaml` antigo, ou do próprio `video.yaml` (lido com o mesmo reparo do
importador, porque esses arquivos foram escritos à mão). A checklist do portão mostra de onde veio e **avisa se outra
fonte tem um título diferente**, em vez de escolher em silêncio. Conferido, só leitura, no vídeo real mais recente do
canal: o título saiu do `video.yaml`, e o único impedimento que sobrou foi o legítimo (duas miniaturas, escolha humana).

Limites de desenho, de propósito: o envio é **sempre privado** (não existe opção de publicar; tornar público é decisão
humana no Studio); declara `containsSyntheticMedia`, porque a produção usa voz e imagens geradas; o padrão é
**simulação** (grava em `publicacao/youtube.json` o que enviaria); credenciais só do ambiente, escopo mínimo
(`youtube.upload`); se a miniatura falhar, o `video_id` fica salvo e a nova tentativa não reenvia o vídeo.

```bash
export YOUTUBE_CLIENT_ID=... YOUTUBE_CLIENT_SECRET=...   # credencial OAuth "App para computador" (Google Cloud)
memoria-pipeline youtube-auth                            # abre o navegador, imprime YOUTUBE_REFRESH_TOKEN (uma vez)
memoria-pipeline approve meu-video --youtube-live        # envio real; sem a flag, só simula
```

Cota: `videos.insert` custa 1 600 das 10 000 unidades diárias padrão. Legendas (`captions.insert`) ficaram de fora
para não pedir um escopo maior; o `.srt` sobe pelo Studio.

> Testado contra um servidor simulado no nível HTTP (queda no meio do envio, recusas, token revogado). **Nunca enviou
> um vídeo de verdade**: isso depende de uma credencial do Google que só o dono do canal pode criar.

## Divulgação no Instagram (Meta Graph API)

Mesmo padrão da publicação no YouTube, com uma diferença que muda o desenho: **o Instagram não tem envio privado**,
`media_publish` publica na hora. Por isso o estágio **`divulgacao`** valida os Shorts (`shorts/NN.mp4` + `shorts/NN.txt`
com a legenda: até 2 200 caracteres e 30 hashtags) e abre um portão cujo texto avisa que aprovar é publicar; só depois
roda o estágio **`meta`**. O padrão é **simulação**; a publicação real exige `--meta-live` e `META_ACCESS_TOKEN` e
`META_IG_USER_ID` no ambiente.

O Reel sobe pelo envio direto do Instagram (`rupload.facebook.com`), sem precisar hospedar o vídeo numa URL pública;
a API processa e o pipeline espera `FINISHED` antes de publicar. O progresso (contêiner, arquivo enviado, mídia
publicada) é gravado a cada passo em `divulgacao/meta.json`, então repetir o estágio nunca publica o mesmo Short duas
vezes, e uma falha no envio do arquivo reaproveita o contêiner. O token vai em cabeçalho (nunca na URL ou no log) e o
cliente se recusa a mandá-lo para um endereço de envio fora de `rupload.facebook.com`.

```bash
export META_ACCESS_TOKEN=... META_IG_USER_ID=...   # conta profissional + token com instagram_content_publish
memoria-pipeline meta-check                        # confere token e conta sem publicar nada
memoria-pipeline approve meu-video --meta-live     # publica de verdade; sem a flag, só simula
```

> Testado contra um servidor simulado da Graph API (contêiner, envio, espera, falha de envio com retomada, erro de
> processamento, destino inesperado). **Nunca publicou de verdade**: exige um app Meta, uma conta profissional e a
> permissão `instagram_content_publish` (revisão de app para uso fora do próprio perfil). Os campos do envio direto
> (`upload_type=resumable`, `rupload.facebook.com`) seguem a documentação que conheço; confira a versão da API
> (`META_GRAPH_VERSION`, padrão `v23.0`) antes do primeiro uso. Facebook Reels e Stories ficaram de fora.

## Imagens por API

`ImageProvider` é uma interface de uma função (`generate(prompt, proporção) → bytes + custo`), como o `LLMProvider`.
Há dois provedores: `fake` (cor sólida derivada do prompt; demonstração e testes) e `gemini` (REST, sem SDK; o modelo
é obrigatório em `GEMINI_IMAGE_MODEL`, sem id chutado, e a chave só vai no cabeçalho). O estágio **`imagens`** lê
`imagens/prompts.md` (um bloco `### id · illustration · 16:9` por imagem), gera, e escreve `imagens/manifest.json` no
mesmo formato que o agente de cenas já lê, com a origem marcada (`ia`, modelo, hash do prompt).

O arquivo `prompts.md` vem do agente do estágio **`imagens_prompts`** (roteiro + `fatos.md` + guia de estilo opcional
em `imagens/estilo.md`), com o mesmo laço dos outros agentes. O validador (que reaproveita o parser do estágio
`imagens`, então não há dois formatos) exige: todo capítulo do roteiro coberto, pelo menos 2 ilustrações e 2
figurinhas por capítulo, bloco sempre dentro do seu capítulo, figurinha 1:1 sobre "fundo verde" (para o recorte),
nenhum pedido de texto ou logotipo e o mesmo teto de custo do estágio seguinte. O system prompt também proíbe
nomear pessoas e marcas reais: o gerador inventaria um rosto; pessoas e fatos reais ficam para fotos de época.

Como cada imagem custa e a IA erra letras:

- prompt que pede texto, logotipo ou legenda é barrado **antes de gastar**;
- há **teto de imagens por execução** (40 por padrão): passou, o estágio para sem chamar a API;
- o manifesto é gravado a cada imagem, então uma falha no meio não perde nem recobra o que já foi gerado; prompt
  editado ou id citado numa nota de rejeição é refeito, o resto não;
- recusa do filtro de segurança de uma imagem não derruba as outras;
- **figurinhas** são geradas sobre fundo verde e recortadas (`recorte.py`, abaixo); o bruto fica em `imagens/brutas/`,
  então se o recorte falhar a nova tentativa não gera nem cobra de novo;
- o estágio tem **portão humano**: ninguém segue com imagem que não viu.

```bash
memoria-pipeline run meu-video --images fake      # demonstração, sem custo
GEMINI_IMAGE_MODEL=... memoria-pipeline run meu-video --images gemini   # cobra; GEMINI_IMAGE_USD_PER_MTOK_OUT opcional p/ custo em US$
```

> Testado com transporte simulado (formato do pedido e da resposta, tentativas, bloqueios, custo). **Nunca gerou uma
> imagem de verdade** neste repositório, e o formato do pedido (`responseModalities`, `imageConfig.aspectRatio`) segue a
> documentação como a conheço.

### Recorte de figurinhas

`memoria-pipeline recortar entrada.png saida.png` (ou automático no estágio `imagens`) transforma fundo verde chapado
em transparência, com Pillow. A cor do fundo é **estimada pela borda** (geradores não devolvem #00FF00 exato) e o
recorte é **recusado** se a borda não for verde, em vez de apagar o desenho. O fundo é o que o verde alcança a partir
das bordas **mais os furos** com a cor exata do fundo (o buraco de uma chave); um verde de outra tonalidade dentro do
objeto é preservado. A borda ganha transparência gradual e só ela perde o reflexo verde: o interior não muda de cor.
Não recorta nem redimensiona, e desconfia de resultado com menos de 10% ou mais de 97% de transparência. Medido em
1024×1024 com ruído de JPEG: cerca de 3 s por figurinha. Testado com imagens sintéticas (ruído, JPEG, verde "folha",
furo, objeto verde interno); **não foi testado com figurinhas geradas por um modelo real**, onde sombras projetadas e
degradês de fundo podem exigir ajuste dos limites no topo de `recorte.py`.

## Resultados medidos

**Avaliação por mutação** (`memoria-pipeline eval`, roda no CI sem chave): 25 falhas do tipo que um modelo comete são
injetadas, uma por vez, num conjunto limpo e inventado. **25 de 25 detectadas** com o código de erro esperado, e **0
falsos alarmes** no conjunto limpo. Se alguém afrouxar um validador, a taxa cai e o CI falha. Limite: mede o que foi
injetado, não os erros futuros do modelo; o validador de números, por exemplo, não distingue "cinco anos" quando
coincide com uma diferença real entre anos.

**Recuperação** (`memoria-pipeline eval`): conjunto sintético de 60 perguntas reescritas sobre 12 empresas de
vocabulário parecido. BM25 chega a recall@5 de 1,00 e recall@3 de 0,97 (MRR 0,65), contra 0,15 e 0,08 da linha de
base sem recuperação; o CI falha se recall@5 cair abaixo de 0,95. O conjunto é fácil de propósito e serve para
detectar regressão. Num dossiê real (54 mil caracteres, 30 fatos, a pergunta é a própria afirmação do fato), recall@1,
@3 e @5 foram 0,70, 0,93 e 1,00; esse número é otimista, porque a afirmação foi escrita pelo modelo a partir do trecho
e compartilha vocabulário com ele.

**BM25 × embeddings × híbrido.** No conjunto sintético (`memoria-pipeline eval --semantic`):

| método | recall@1 | recall@3 | recall@5 | MRR |
|---|---|---|---|---|
| BM25 | 0,38 | 0,97 | 1,00 | 0,65 |
| embeddings | 0,72 | 0,98 | 0,98 | 0,85 |
| híbrido | 0,57 | 1,00 | 1,00 | 0,78 |

No dossiê real (92 trechos), o resultado depende de como a pergunta é escrita:

| método | recall@5, pergunta leiga (39) | recall@5, a própria afirmação (39) | fatos cobertos pelas consultas do agente (37) |
|---|---|---|---|
| BM25 | 0,13 | 1,00 | **27** |
| embeddings | **0,49** | 0,95 | 17 |
| híbrido | 0,38 | 1,00 | 23 |

A última coluna é a que decide o padrão do pipeline: usa as 19 consultas que o agente gerou numa execução real, quatro
trechos por consulta, e conta os fatos de outra execução (dossiê inteiro) cujo trecho literal chegou ao prompt. Limites:
um só dossiê; as perguntas leigas foram escritas de propósito sem as palavras do texto; e só conta o trecho exato da
citação, então o mesmo fato dito em outro ponto vale como erro. O dossiê é privado, por isso só os agregados estão aqui.

**Execuções reais** (Claude Opus 5.5, dossiê e capítulo reais de um vídeo do canal, uma execução cada, sem repetição):

| Estágio | Tentativas até passar nos validadores | Custo |
|---|---|---|
| fatos (30 fatos, dossiê inteiro no prompt) | 2 | US$ 0,61 |
| fatos (29 fatos, RAG: 49 de 92 trechos, 57% dos caracteres) | 3 | US$ 0,75 |
| roteiro (~1.100 palavras) | 3 | US$ 0,47–0,61 |
| cenas (capítulo de 80 s, 12 cenas) | 1 | US$ 0,15 |
| crítico visual (1 correção, 24 quadros) | — | US$ 0,50 |

São medidas de uma execução, não de um conjunto de vídeos. Neste dossiê de 54 mil caracteres o RAG **não economizou**: o planejamento das consultas e uma tentativa a mais custaram mais do que enviar o texto inteiro. O ganho esperado está em dossiês que não cabem no contexto, ainda não medido. O pipeline ainda não acumulou histórico de aprovações
humanas suficiente para taxas de aprovação por portão: o `report` as calcula a partir do `state.yaml` conforme o uso.
Por isso **não há aqui taxa de aprovação nem comparação com o fluxo manual**.

## O que não está feito

- **Juiz calibrado com humanos:** exige rótulos de aprovação e rejeição; o `state.yaml` já registra cada decisão com
  nota, mas ainda não há volume.
- **Qualidade narrativa:** os validadores garantem fidelidade aos fatos, não que o roteiro seja bom. Os roteiros
  gerados saem secos; isso é avaliação humana, não código.
- **Provedor Gemini** sem teste real; **narração e trilha** continuam passos manuais ou do pipeline
  original (privado). Serviços de terceiros acionados por automação de navegador ficam fora do repositório.
- **Demonstração em vídeo:** não gravada. O substituto é `examples/offline_demo.py` ou `serve --demo`, reproduzíveis por qualquer pessoa.

## Código

| | |
|---|---|
| [`stages.py`](src/memoria_pipeline/stages.py), [`graph.py`](src/memoria_pipeline/graph.py) | Grafo declarativo de 22 estágios → grafo LangGraph (nó por estágio e capítulo, `interrupt()` nos portões, laço de rejeição) |
| [`state.py`](src/memoria_pipeline/state.py), [`runner.py`](src/memoria_pipeline/runner.py), [`events.py`](src/memoria_pipeline/events.py) | Estado por estágio e capítulo, retomada, custo, log de eventos |
| [`agents/`](src/memoria_pipeline/agents) | Agentes de fatos, roteiro e cenas; adaptador de montagem com o laço do crítico |
| [`validators.py`](src/memoria_pipeline/validators.py), [`numeros.py`](src/memoria_pipeline/numeros.py) | Validadores de fatos, roteiro e título; leitor de números falados em pt-BR |
| [`scenes.py`](src/memoria_pipeline/scenes.py), [`layout.py`](src/memoria_pipeline/layout.py), [`compiler.py`](src/memoria_pipeline/compiler.py) | Spec de cenas, layout determinístico, compilador para HyperFrames |
| [`critic.py`](src/memoria_pipeline/critic.py) | Crítico visual: checagens por código e parecer do modelo |
| [`rag.py`](src/memoria_pipeline/rag.py) | Divisão em trechos com deslocamentos, BM25, localização de citações |
| [`embeddings.py`](src/memoria_pipeline/embeddings.py) | Recuperação semântica local e híbrida (extra opcional) |
| [`api.py`](src/memoria_pipeline/api.py), [`web/`](src/memoria_pipeline/web) | API HTTP, trabalhos em segundo plano, interface web dos portões |
| [`youtube.py`](src/memoria_pipeline/youtube.py), [`publish.py`](src/memoria_pipeline/publish.py) | Pacote de publicação, envio retomável e miniatura no YouTube (sempre privado) |
| [`meta.py`](src/memoria_pipeline/meta.py), [`divulgacao.py`](src/memoria_pipeline/divulgacao.py) | Reels no Instagram pela Graph API (portão antes, simulação por padrão) |
| [`agents/imagens_prompts.py`](src/memoria_pipeline/agents/imagens_prompts.py) | Agente que escreve os prompts de imagem (cobertura por capítulo, figurinhas, sem texto) |
| [`recorte.py`](src/memoria_pipeline/recorte.py) | Recorte de fundo verde por cor estimada da borda, furos e borda suave |
| [`images.py`](src/memoria_pipeline/images.py), [`imagens.py`](src/memoria_pipeline/imagens.py) | `ImageProvider` (Gemini, fake) e estágio de imagens com teto de custo e retomada |
| [`webhook.py`](src/memoria_pipeline/webhook.py), [`integrations/n8n/`](integrations/n8n) | Aviso de saída assinado e fluxos do n8n |
| [`demo.py`](src/memoria_pipeline/demo.py), [`render.yaml`](render.yaml) | Demonstração pública: sessões isoladas, limites, deploy gratuito |
| [`evals.py`](src/memoria_pipeline/evals.py), [`metrics.py`](src/memoria_pipeline/metrics.py) | Avaliação por mutação e métricas por execução |
| [`docs/`](docs) | Estágios, plano, fronteira de publicação, manifesto de extração |

## Desenvolvimento

```bash
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"   # Linux/macOS: .venv/bin/python
.venv/Scripts/python -m pytest && .venv/Scripts/python -m ruff check .
```

Com [uv](https://docs.astral.sh/uv/): `uv sync --locked --extra dev` instala as versões travadas em `uv.lock` (o CI faz o mesmo).

O render e o `hyperframes check` precisam de Node.js (`npx`); os testes não precisam.

## Fronteira de publicação

Repositório público: sem chaves, sem mídia de terceiros, sem dados do canal nem de clientes. Detalhes em
[`docs/publication-boundary.md`](docs/publication-boundary.md).

## Licença

MIT.
