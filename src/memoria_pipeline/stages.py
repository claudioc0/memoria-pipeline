"""Grafo de estágios da produção de um vídeo (definição declarativa).

Cada estágio diz: que tipo de trabalho é, o que lê, o que produz, se tem portão humano e qual parte do
pipeline original (scripts do canal) ele substitui. O grafo LangGraph da Fase 2 é gerado a partir daqui.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Kind(StrEnum):
    AGENT = "agent"  # LLM decide ou escreve; saída validada por schema/validadores
    DETERMINISTIC = "deterministic"  # código puro (ffmpeg, render, cortes, normalização)
    PROVIDER = "provider"  # serviço externo atrás de interface (TTS, imagem)
    EXTERNAL = "external"  # passo manual fora do sistema (hoje); vira provider quando houver API
    HUMAN = "human"  # só decisão humana


@dataclass(frozen=True)
class StageSpec:
    id: str
    title: str
    kind: Kind
    needs: tuple[str, ...] = ()
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    gate: bool = False  # termina em awaiting_approval
    per_chapter: bool = False
    legacy: tuple[str, ...] = ()  # scripts do pipeline original que este estágio substitui/envolve
    phase: int = 2  # fase do plano em que o estágio fica automatizado
    note: str = ""
    validators: tuple[str, ...] = field(default=())  # checagens determinísticas sobre a saída do agente


STAGES: tuple[StageSpec, ...] = (
    StageSpec(
        "pauta",
        "Escolha do tema",
        Kind.AGENT,
        gate=True,
        reads=("pesquisa/nicho/*", "sinais externos"),
        writes=("pesquisa/pautas.md",),
        legacy=("pautas.py", "nicho_scout.py", "titulos_scout.py", "shorts_scout.py", "sinais_demanda.py"),
        phase=3,
        note="3 candidatos com demanda provada e justificativa; o humano escolhe.",
    ),
    StageSpec(
        "dossie",
        "Dossiê de pesquisa",
        Kind.EXTERNAL,
        needs=("pauta",),
        reads=("pesquisa/prompt.md",),
        writes=("pesquisa/dossie.md",),
        legacy=("novo_video.py",),
        phase=3,
        note="Hoje manual (Deep Research no app). Provider de pesquisa com citações quando houver API.",
    ),
    StageSpec(
        "fatos",
        "Fatos e tese",
        Kind.AGENT,
        needs=("dossie",),
        reads=("pesquisa/dossie.md",),
        writes=("pesquisa/fatos.md",),
        gate=True,
        phase=3,
        validators=("toda afirmação numérica tem fonte", "seção separada para [não confirmado]"),
        note="Linha do tempo, números com fonte, divergências e tese em 1–2 frases.",
    ),
    StageSpec(
        "roteiro",
        "Roteiro",
        Kind.AGENT,
        needs=("fatos",),
        reads=("pesquisa/fatos.md", "regras do canal"),
        writes=("roteiro.md", "roteiro.fatos.json", "titulo.txt"),
        gate=True,
        phase=3,
        validators=(
            "contagem de palavras",
            "pausas antes de revelações",
            "frase inteira antes da pausa",
            "grafias para o TTS",
            "termos proibidos do vídeo",
            "só fatos de fatos.md",
            "marcas do primeiro minuto",
        ),
        note="Gate duplo: título e roteiro.",
    ),
    StageSpec(
        "narracao",
        "Narração",
        Kind.PROVIDER,
        needs=("roteiro",),
        reads=("roteiro.md",),
        writes=("capitulos/NN/audio/narracao.wav", "timing.json", "legendas.srt"),
        legacy=("narracao.py", "tts.py"),
        phase=2,
        note="Cota diária do provedor: retomada pelo cache.",
    ),
    StageSpec(
        "narracao_qa",
        "Revisão da narração",
        Kind.DETERMINISTIC,
        needs=("narracao",),
        reads=("capitulos/NN/audio/*",),
        writes=("revisao_audio/finais.wav", "narracao.wav enxuta"),
        gate=True,
        legacy=("limpar_estouros.py", "revisar_cortes.py", "entonacao.py", "enxugar_narracao.py"),
        phase=2,
        note="Detecta estouro, fim cortado, tom de pergunta; o humano ouve antes da montagem.",
    ),
    StageSpec(
        "imagens_prompts",
        "Prompts de imagem",
        Kind.AGENT,
        needs=("roteiro",),
        reads=("roteiro.md", "timing.json"),
        writes=("imagens/prompts.md",),
        phase=3,
        validators=("sem texto e sem logo nos prompts", "figurinhas no bloco do seu capítulo"),
    ),
    StageSpec(
        "imagens",
        "Imagens",
        Kind.PROVIDER,
        needs=("imagens_prompts",),
        reads=("imagens/prompts.md",),
        writes=("imagens/*.jpg", "imagens/*.png", "imagens/manifest.json"),
        gate=True,
        legacy=(
            "imagens_gemini.py",
            "gemini_robo.py",
            "figurinha_png.py",
            "figurinha_limpar.py",
            "fotos_commons.py",
            "stock.py",
        ),
        phase=2,
        note="API de imagem (ImageProvider). Portão humano: a geração custa e a IA erra. O robô de navegador fica privado.",
    ),
    StageSpec(
        "trilha",
        "Trilha",
        Kind.DETERMINISTIC,
        needs=("roteiro",),
        reads=("climas", "acervo"),
        writes=("musica/capNN.mp3", "musica/escolha.md"),
        legacy=("trilha_auto.py", "acervo_musica.py", "nivelar_trilha.py", "estender_trilha.py"),
        phase=2,
    ),
    StageSpec(
        "cenas",
        "Cenas do capítulo",
        Kind.AGENT,
        needs=("narracao_qa", "imagens", "trilha"),
        per_chapter=True,
        reads=("timing.json", "roteiro.md", "imagens/*"),
        writes=("capitulos/NN/cenas.json",),
        phase=3,
        validators=(
            "schema da spec de cenas",
            "palavra-chave no instante em que é dita",
            "nenhuma cena sem movimento",
            "texto dentro do quadro",
        ),
        note="Spec declarativa validada; o compilador gera a composição HyperFrames (hoje: gerar_cenas.py à mão).",
    ),
    StageSpec(
        "montagem",
        "Composição e checagem",
        Kind.DETERMINISTIC,
        needs=("cenas",),
        per_chapter=True,
        reads=("cenas.json",),
        writes=("capitulos/NN/composicao/*",),
        legacy=("novo_capitulo.py", "cenas_arquivo.py", "retimar_capitulo.py", "storyboard.py"),
        phase=4,
        note="Compila a spec e roda `hyperframes check` + snapshots; o crítico visual lê a folha de contato.",
    ),
    StageSpec(
        "critico",
        "Crítico visual",
        Kind.AGENT,
        needs=("montagem",),
        per_chapter=True,
        reads=("snapshots/contact-sheet*.jpg", "check.json"),
        writes=("composicao/autocritica.md",),
        phase=4,
        validators=(
            "nota de 1 a 10 por cena em 5 critérios",
            "no máximo 3 rodadas de correção",
            "relatório dos problemas que sobraram",
        ),
        note="Nota por cena; até 3 rodadas de correção antes de chamar o humano.",
    ),
    StageSpec(
        "capitulo_gate",
        "Aprovação do capítulo",
        Kind.HUMAN,
        needs=("critico",),
        per_chapter=True,
        gate=True,
        phase=2,
        note="Prévia do capítulo renderizado; aprova ou devolve com nota.",
    ),
    StageSpec(
        "render",
        "Render dos capítulos",
        Kind.DETERMINISTIC,
        needs=("capitulo_gate",),
        per_chapter=True,
        reads=("composicao/index.html",),
        writes=("capitulos/NN/NN.mp4",),
        phase=2,
    ),
    StageSpec(
        "final",
        "Vídeo final",
        Kind.DETERMINISTIC,
        needs=("render",),
        reads=("capitulos/*/NN.mp4",),
        writes=("final/<slug>.mp4", "final/legendas.srt"),
        legacy=("finalizar.py", "revisar_render.py"),
        phase=2,
        validators=("-14 LUFS ±1", "pico real ≤ -1 dBTP", "capítulos começam em 00:00"),
    ),
    StageSpec(
        "descricao",
        "Descrição e créditos",
        Kind.AGENT,
        needs=("final",),
        reads=("fatos.md", "creditos.md", "final/*"),
        writes=("final/descricao.md",),
        phase=3,
        validators=("créditos de toda foto licenciada", "fontes citadas existem em fatos.md"),
    ),
    StageSpec(
        "miniaturas",
        "Miniaturas",
        Kind.AGENT,
        needs=("final",),
        reads=("roteiro.md", "imagens/reais/*"),
        writes=("thumbnail/*.png",),
        gate=True,
        phase=3,
        note="Conceitos + render determinístico em HTML; teste de leitura a 168 px.",
    ),
    StageSpec(
        "short",
        "Short",
        Kind.AGENT,
        needs=("final",),
        reads=("roteiro.md", "final/*.mp4"),
        writes=("shorts/*",),
        gate=True,
        phase=3,
    ),
    StageSpec(
        "publicacao",
        "Publicação",
        Kind.DETERMINISTIC,
        needs=("descricao", "miniaturas"),
        reads=("final/<slug>.mp4", "titulo.txt", "final/descricao.md", "thumbnail/*"),
        writes=("publicacao/pacote.json", "publicacao/checklist.md"),
        gate=True,
        phase=6,
        note="Monta e valida o pacote (limites do YouTube). Aprovar autoriza o envio privado.",
    ),
    StageSpec(
        "youtube",
        "Envio ao YouTube (privado)",
        Kind.PROVIDER,
        needs=("publicacao",),
        writes=("publicacao/youtube.json",),
        phase=6,
        note="Sempre privado; tornar público é decisão humana no Studio. Sem credenciais, só simula.",
    ),
    StageSpec(
        "divulgacao",
        "Divulgação (Reels)",
        Kind.DETERMINISTIC,
        needs=("short",),
        reads=("shorts/*.mp4", "shorts/*.txt"),
        writes=("divulgacao/reels.md",),
        gate=True,
        phase=6,
        note="Valida Shorts e legendas. O Instagram publica na hora: aprovar autoriza publicar.",
    ),
    StageSpec(
        "meta",
        "Publicação no Instagram",
        Kind.PROVIDER,
        needs=("divulgacao",),
        writes=("divulgacao/meta.json",),
        phase=6,
        note="Reels pela Graph API, só após o portão. Sem credenciais ou sem --meta-live, só simula.",
    ),
)

BY_ID = {s.id: s for s in STAGES}


def topological_order(stages: tuple[StageSpec, ...] = STAGES) -> list[str]:
    """Ordem estável de execução; levanta ValueError se houver dependência inexistente ou ciclo."""
    ids = {s.id for s in stages}
    for s in stages:
        missing = [n for n in s.needs if n not in ids]
        if missing:
            raise ValueError(f"{s.id} depende de estágio inexistente: {missing}")
    done: list[str] = []
    pending = list(stages)
    while pending:
        ready = [s for s in pending if all(n in done for n in s.needs)]
        if not ready:
            raise ValueError(f"ciclo entre: {[s.id for s in pending]}")
        done.append(ready[0].id)
        pending.remove(ready[0])
    return done
