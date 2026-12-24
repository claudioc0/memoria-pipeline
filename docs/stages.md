# Estágios

Gerado por `docs/gerar_stages_md.py` a partir de [`stages.py`](../src/memoria_pipeline/stages.py).

22 estágios: 9 agente, 7 código, 4 provedor, 1 manual hoje, 1 humano.

```mermaid
flowchart LR
  pauta{{"Escolha do tema"}}
  dossie["Dossiê de pesquisa"]
  fatos{{"Fatos e tese"}}
  roteiro{{"Roteiro"}}
  narracao["Narração"]
  narracao_qa{{"Revisão da narração"}}
  imagens_prompts["Prompts de imagem"]
  imagens{{"Imagens"}}
  trilha["Trilha"]
  cenas["Cenas do capítulo"]
  montagem["Composição e checagem"]
  critico["Crítico visual"]
  capitulo_gate{{"Aprovação do capítulo"}}
  render["Render dos capítulos"]
  final["Vídeo final"]
  descricao["Descrição e créditos"]
  miniaturas{{"Miniaturas"}}
  short{{"Short"}}
  publicacao{{"Publicação"}}
  youtube["Envio ao YouTube (privado)"]
  divulgacao{{"Divulgação (Reels)"}}
  meta["Publicação no Instagram"]
  pauta --> dossie
  dossie --> fatos
  fatos --> roteiro
  roteiro --> narracao
  narracao --> narracao_qa
  roteiro --> imagens_prompts
  imagens_prompts --> imagens
  roteiro --> trilha
  narracao_qa --> cenas
  imagens --> cenas
  trilha --> cenas
  cenas --> montagem
  montagem --> critico
  critico --> capitulo_gate
  capitulo_gate --> render
  render --> final
  final --> descricao
  final --> miniaturas
  final --> short
  descricao --> publicacao
  miniaturas --> publicacao
  publicacao --> youtube
  short --> divulgacao
  divulgacao --> meta
```

Losango duplo = termina em portão de aprovação humana.

| Estágio | Tipo | Portão | Por capítulo | Fase | Substitui (scripts originais) | Validadores |
|---|---|---|---|---|---|---|
| `pauta` | agente | sim |  | 3 | `pautas.py`, `nicho_scout.py`, `titulos_scout.py`, `shorts_scout.py`, `sinais_demanda.py` |  |
| `dossie` | manual hoje |  |  | 3 | `novo_video.py` |  |
| `fatos` | agente | sim |  | 3 |  | toda afirmação numérica tem fonte; seção separada para [não confirmado] |
| `roteiro` | agente | sim |  | 3 |  | contagem de palavras; pausas antes de revelações; frase inteira antes da pausa; grafias para o TTS; termos proibidos do vídeo; só fatos de fatos.md; marcas do primeiro minuto |
| `narracao` | provedor |  |  | 2 | `narracao.py`, `tts.py` |  |
| `narracao_qa` | código | sim |  | 2 | `limpar_estouros.py`, `revisar_cortes.py`, `entonacao.py`, `enxugar_narracao.py` |  |
| `imagens_prompts` | agente |  |  | 3 |  | sem texto e sem logo nos prompts; figurinhas no bloco do seu capítulo |
| `imagens` | provedor | sim |  | 2 | `imagens_gemini.py`, `gemini_robo.py`, `figurinha_png.py`, `figurinha_limpar.py`, `fotos_commons.py`, `stock.py` |  |
| `trilha` | código |  |  | 2 | `trilha_auto.py`, `acervo_musica.py`, `nivelar_trilha.py`, `estender_trilha.py` |  |
| `cenas` | agente |  | sim | 3 |  | schema da spec de cenas; palavra-chave no instante em que é dita; nenhuma cena sem movimento; texto dentro do quadro |
| `montagem` | código |  | sim | 4 | `novo_capitulo.py`, `cenas_arquivo.py`, `retimar_capitulo.py`, `storyboard.py` |  |
| `critico` | agente |  | sim | 4 |  | nota de 1 a 10 por cena em 5 critérios; no máximo 3 rodadas de correção; relatório dos problemas que sobraram |
| `capitulo_gate` | humano | sim | sim | 2 |  |  |
| `render` | código |  | sim | 2 |  |  |
| `final` | código |  |  | 2 | `finalizar.py`, `revisar_render.py` | -14 LUFS ±1; pico real ≤ -1 dBTP; capítulos começam em 00:00 |
| `descricao` | agente |  |  | 3 |  | créditos de toda foto licenciada; fontes citadas existem em fatos.md |
| `miniaturas` | agente | sim |  | 3 |  |  |
| `short` | agente | sim |  | 3 |  |  |
| `publicacao` | código | sim |  | 6 |  |  |
| `youtube` | provedor |  |  | 6 |  |  |
| `divulgacao` | código | sim |  | 6 |  |  |
| `meta` | provedor |  |  | 6 |  |  |

## Notas

- **pauta**: 3 candidatos com demanda provada e justificativa; o humano escolhe.
- **dossie**: Hoje manual (Deep Research no app). Provider de pesquisa com citações quando houver API.
- **fatos**: Linha do tempo, números com fonte, divergências e tese em 1–2 frases.
- **roteiro**: Gate duplo: título e roteiro.
- **narracao**: Cota diária do provedor: retomada pelo cache.
- **narracao_qa**: Detecta estouro, fim cortado, tom de pergunta; o humano ouve antes da montagem.
- **imagens**: API de imagem (ImageProvider). Portão humano: a geração custa e a IA erra. O robô de navegador fica privado.
- **cenas**: Spec declarativa validada; o compilador gera a composição HyperFrames (hoje: gerar_cenas.py à mão).
- **montagem**: Compila a spec e roda `hyperframes check` + snapshots; o crítico visual lê a folha de contato.
- **critico**: Nota por cena; até 3 rodadas de correção antes de chamar o humano.
- **capitulo_gate**: Prévia do capítulo renderizado; aprova ou devolve com nota.
- **miniaturas**: Conceitos + render determinístico em HTML; teste de leitura a 168 px.
- **publicacao**: Monta e valida o pacote (limites do YouTube). Aprovar autoriza o envio privado.
- **youtube**: Sempre privado; tornar público é decisão humana no Studio. Sem credenciais, só simula.
- **divulgacao**: Valida Shorts e legendas. O Instagram publica na hora: aprovar autoriza publicar.
- **meta**: Reels pela Graph API, só após o portão. Sem credenciais ou sem --meta-live, só simula.
