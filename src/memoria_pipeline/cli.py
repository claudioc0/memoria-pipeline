"""Linha de comando: init, import-legacy, status, run, approve, reject, events, serve.

Adaptadores: `--stub` percorre o grafo inteiro sem custo (demonstração); com `MEMORIA_LEGACY_DIR` apontando para a
pasta do pipeline original, os estágios determinísticos rodam os scripts de lá; sem nenhum dos dois, todo estágio vira
passo manual (o grafo para e pede ao humano).
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .adapters import Registry, legacy_registry, stub_registry
from .embeddings import RETRIEVERS, EmbeddingsUnavailable, retriever_factory
from .events import EventLog
from .legacy import import_video_yaml
from .runner import Outcome, Runner, run_dir_for
from .state import VideoState


def registry_from_options(
    stub: bool,
    agents: str | None,
    visual_review: bool = False,
    youtube_live: bool = False,
    meta_live: bool = False,
    images: str | None = None,
    retriever: str = "bm25",
) -> Registry:
    """Adaptadores conforme as opções. `agents` None = sem LLM; "" = provedor padrão; "anthropic"/"gemini"."""
    if stub:
        return stub_registry()
    registry: Registry = {}
    legacy = os.environ.get("MEMORIA_LEGACY_DIR")
    if legacy:
        registry.update(legacy_registry(Path(legacy), os.environ.get("MEMORIA_RENDER_TMP")))
    if agents is not None:  # chamadas reais à API: só quando pedido explicitamente
        from .agents import agent_registry
        from .llm import provider_from_env

        registry.update(
            agent_registry(provider_from_env(agents or None), visual_review, retriever_factory(retriever))
        )
    from .divulgacao import divulgacao_registry
    from .publish import publish_registry

    registry.update(publish_registry(youtube_live))  # sem --youtube-live só simula o envio
    if images:  # geração de imagem custa: só quando pedida (--images fake|gemini)
        from .imagens import images_registry
        from .images import provider_from_name

        registry.update(images_registry(provider_from_name(images)))
    registry.update(divulgacao_registry(meta_live))  # sem --meta-live só simula (o Instagram publica na hora)
    return registry


def _registry(args: argparse.Namespace) -> Registry:
    return registry_from_options(
        args.stub,
        getattr(args, "agents", None),
        getattr(args, "visual_review", False),
        getattr(args, "youtube_live", False),
        getattr(args, "meta_live", False),
        getattr(args, "images", None),
        getattr(args, "retriever", "bm25"),
    )


def _show(out: Outcome) -> int:
    if out.kind == "gate":
        g = out.gate or {}
        where = f"{g['stage']}" + (f" (capítulo {g['item']})" if g.get("item") else "")
        tipo = "PASSO MANUAL: faça e aprove" if g.get("gate") == "manual" else "APROVAÇÃO"
        print(f"\n⏸  {tipo} — {g['title']} [{where}]")
        for a in g.get("artifacts", []):
            print(f"   artefato: {a}")
        if g.get("writes") and g.get("gate") == "manual":
            print(f"   esperado: {', '.join(g['writes'])}")
        if g.get("note"):
            print(f"   nota: {g['note']}")
        print('   → `approve` ou `reject --note "o que ajustar"`')
        return 0
    if out.kind == "failed":
        print(f"\n✖ falhou em {out.failed}\n   corrija e rode `run` de novo para tentar outra vez")
        return 1
    print("\n✔ todos os estágios concluídos")
    return 0


def _runner(args: argparse.Namespace) -> Runner:
    return Runner(run_dir_for(args.runs_dir, args.slug), _registry(args))


def cmd_init(args: argparse.Namespace) -> int:
    chapters = [f"{i:02d}" for i in range(1, args.chapters + 1)]
    run_dir = Runner.init(Path(args.runs_dir), args.slug, args.tema, chapters)
    print(f"execução criada: {run_dir}")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    st = import_video_yaml(Path(args.video_yaml))
    st.chapters = [f"{i:02d}" for i in range(1, args.chapters + 1)]
    run_dir = run_dir_for(args.runs_dir, st.slug)
    st.save(run_dir / "state.yaml")
    print(f"importado: {st.slug} → {run_dir / 'state.yaml'}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    st = VideoState.load(run_dir_for(args.runs_dir, args.slug) / "state.yaml")
    print(f"{st.slug} — {st.tema}")
    for s in st.order:
        rec = st.stages[s]
        extra = f"  ({len(rec.items)} capítulos)" if rec.items else ""
        tent = f"  tentativas: {rec.attempts}" if rec.attempts else ""
        print(f"  {st.status_of(s).value:18} {s}{extra}{tent}")
    c = st.total_cost()
    print(f"custo: {c.input_tokens} tokens in / {c.output_tokens} out · US$ {c.usd:.2f} · {c.seconds:.0f}s")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    r = _runner(args)
    try:
        return _show(r.run())
    finally:
        r.close()


def cmd_decide(args: argparse.Namespace, approve: bool) -> int:
    r = _runner(args)
    try:
        return _show(r.decide(approve, args.note or ""))
    finally:
        r.close()


def cmd_events(args: argparse.Namespace) -> int:
    for e in EventLog(run_dir_for(args.runs_dir, args.slug) / "events.jsonl").read():
        rest = {k: v for k, v in e.items() if k not in ("at", "event")}
        print(e["at"], e["event"], rest)
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from .metrics import report_markdown, video_metrics

    runs = Path(args.runs_dir)
    slugs = args.slugs or sorted(p.parent.name for p in runs.glob("*/state.yaml"))
    if not slugs:
        print(f"nenhuma execução em {runs}")
        return 1
    print(report_markdown([video_metrics(run_dir_for(runs, s)) for s in slugs]))
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    from .agents.base import read_text_tolerant
    from .rag import chunk_text

    target = Path(args.path)
    if not target.exists():
        print(f"não existe: {target}")
        return 1
    files = sorted(target.rglob("*.md")) if target.is_dir() else [target]
    chunks, owner = [], {}
    for f in files:
        for c in chunk_text(read_text_tolerant(f)):
            c = type(c)(f"{len(chunks) + 1:04d}", c.text, c.start, c.end, c.heading)
            chunks.append(c)
            owner[c.id] = f.name
    if not chunks:
        print(f"nada para indexar em {target}")
        return 1
    digits = "6.4f" if args.retriever == "hibrido" else "5.2f"  # a fusão por posição soma frações pequenas
    for hit in retriever_factory(args.retriever)(chunks).search(args.query, args.k):
        c = hit.chunk
        print(
            f"[{hit.score:{digits}}] {owner[c.id]} · {c.heading or '-'}\n    {' '.join(c.text.split())[:240]}"
        )
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .evals import run_eval

    rep = run_eval(retrievers={n: retriever_factory(n) for n in RETRIEVERS[1:]} if args.semantic else None)
    print(rep.markdown())
    return 0 if rep.ok else 1


def cmd_serve(args: argparse.Namespace) -> int:
    try:
        import uvicorn

        from .api import create_app, token_from_env
        from .webhook import notifier_from_env
    except ImportError:
        print("faltam as dependências da API: pip install 'memoria-pipeline[api]'")
        return 1
    if args.demo or os.environ.get("MEMORIA_DEMO") == "1":
        return _serve_demo(args)
    token = token_from_env()
    if args.host not in ("127.0.0.1", "localhost", "::1") and not token:
        print("recusado: para escutar fora do endereço local defina MEMORIA_API_TOKEN")
        return 1
    runs = Path(args.runs_dir)
    runs.mkdir(parents=True, exist_ok=True)
    app = create_app(
        runs,
        lambda: registry_from_options(
            args.stub,
            args.agents,
            args.visual_review,
            args.youtube_live,
            args.meta_live,
            args.images,
            args.retriever,
        ),
        token=token,
        notifier=notifier_from_env(),
        public_url=os.environ.get("MEMORIA_PUBLIC_URL"),
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


def _serve_demo(args: argparse.Namespace) -> int:
    """Endereço público sem token: por isso nada que use chave, custe ou publique pode estar ligado."""
    import tempfile

    import uvicorn

    from .demo import DemoServer

    if args.agents is not None or args.visual_review or args.youtube_live or args.meta_live or args.images:
        print("recusado: --demo é aberto ao público e não combina com agentes reais, imagens ou publicação")
        return 1
    with tempfile.TemporaryDirectory(prefix="memoria-demo-", ignore_cleanup_errors=True) as root:
        uvicorn.run(DemoServer(Path(root)), host=args.host, port=args.port, log_level="info")
    return 0


def cmd_recortar(args: argparse.Namespace) -> int:
    from .recorte import CutoutError, cutout

    src = Path(args.entrada)
    if not src.is_file():
        print(f"não existe: {src}")
        return 1
    try:
        res = cutout(src.read_bytes())
    except CutoutError as exc:
        print(f"recorte recusado: {exc}")
        return 1
    Path(args.saida).write_bytes(res.png)
    print(
        f"ok: {args.saida} ({res.size[0]}x{res.size[1]}, {res.transparent:.0%} transparente, fundo {res.key})"
    )
    return 0


def cmd_meta_check(args: argparse.Namespace) -> int:
    from .meta import MetaClient, MetaCredentials, MetaError

    creds = MetaCredentials.from_env()
    if creds is None:
        print("defina META_ACCESS_TOKEN e META_IG_USER_ID")
        return 1
    try:
        info = MetaClient(creds).whoami()
    except MetaError as exc:
        print(f"falhou: {exc}")
        return 1
    print(f"ok: conta @{info.get('username', '?')} (id {info.get('id')}), Graph API {creds.version}")
    return 0


def cmd_youtube_auth(args: argparse.Namespace) -> int:
    """Fluxo de app instalado com redirecionamento local. Imprime só o refresh token; guarde-o no ambiente."""
    import secrets
    import webbrowser
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs, urlsplit

    from .youtube import authorization_url, exchange_code

    client_id, secret = os.environ.get("YOUTUBE_CLIENT_ID"), os.environ.get("YOUTUBE_CLIENT_SECRET")
    if not client_id or not secret:
        print(
            "defina YOUTUBE_CLIENT_ID e YOUTUBE_CLIENT_SECRET (credencial OAuth do tipo 'App para computador')"
        )
        return 1
    state, got = secrets.token_urlsafe(16), {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            got.update({k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Autorizado. Pode fechar esta aba.")

        def log_message(self, *_):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = authorization_url(client_id, redirect, state)
    print("Abra este endereço e autorize (tentando abrir o navegador):\n" + url)
    webbrowser.open(url)
    server.handle_request()
    server.server_close()
    if got.get("state") != state or "code" not in got:
        print(f"autorização não concluída ({got.get('error', 'resposta inesperada')})")
        return 1
    print("\nYOUTUBE_REFRESH_TOKEN=" + exchange_code(client_id, secret, got["code"], redirect))
    print("Guarde no ambiente do servidor. Não cole em chats nem versione.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="memoria-pipeline", description=__doc__.split("\n")[0])
    ap.add_argument("--runs-dir", default="runs", help="pasta das execuções (padrão: ./runs)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init", help="cria uma execução")
    p.add_argument("slug")
    p.add_argument("--tema", required=True)
    p.add_argument("--chapters", type=int, default=7)
    p.set_defaults(fn=cmd_init)

    p = sub.add_parser("import-legacy", help="cria uma execução a partir de um video.yaml antigo")
    p.add_argument("video_yaml")
    p.add_argument("--chapters", type=int, default=7)
    p.set_defaults(fn=cmd_import)

    for name, fn, helptext in (
        ("status", cmd_status, "estado de cada estágio"),
        ("run", cmd_run, "roda até o próximo portão"),
        ("approve", lambda a: cmd_decide(a, True), "aprova o portão pendente"),
        ("reject", lambda a: cmd_decide(a, False), "rejeita o portão pendente (use --note)"),
        ("events", cmd_events, "log de eventos"),
    ):
        p = sub.add_parser(name, help=helptext)
        p.add_argument("slug")
        if name in ("run", "approve", "reject"):
            p.add_argument("--stub", action="store_true", help="adaptadores de mentira (demonstração)")
            p.add_argument(
                "--agents",
                nargs="?",
                const="",
                default=None,
                metavar="PROVEDOR",
                help="liga os agentes de LLM (gemini, o padrão, ou anthropic); usa a API e pode gerar custo",
            )
            p.add_argument(
                "--visual-review",
                action="store_true",
                help="liga o crítico visual na montagem (renderiza quadros; custa chamadas com imagem)",
            )
            p.add_argument(
                "--youtube-live",
                action="store_true",
                help="envia de verdade ao YouTube (sempre PRIVADO; pede YOUTUBE_* no ambiente). Sem isto, simula",
            )
            p.add_argument(
                "--images",
                choices=("fake", "gemini"),
                default=None,
                help="gera as imagens por API (gemini cobra; fake é demonstração). Sem isto, o estágio é manual",
            )
            p.add_argument(
                "--retriever",
                choices=RETRIEVERS,
                default="bm25",
                help="busca do agente de fatos em dossiê longo (embeddings e hibrido: extra [embeddings], modelo local)",
            )
            p.add_argument(
                "--meta-live",
                action="store_true",
                help="publica de verdade no Instagram (NÃO há modo privado; pede META_* no ambiente). Sem isto, simula",
            )
        if name in ("approve", "reject"):
            p.add_argument("--note", default="")
        p.set_defaults(fn=fn)

    p = sub.add_parser("report", help="custo, tempo e aprovação por vídeo (lê state.yaml e *.validacao.json)")
    p.add_argument("slugs", nargs="*")
    p.set_defaults(fn=cmd_report)

    p = sub.add_parser("search", help="busca em um arquivo ou pasta de .md (ex.: roteiros anteriores)")
    p.add_argument("path")
    p.add_argument("query")
    p.add_argument("-k", type=int, default=5)
    p.add_argument("--retriever", choices=RETRIEVERS, default="bm25")
    p.set_defaults(fn=cmd_search)

    p = sub.add_parser("eval", help="avaliação por mutação dos validadores (offline, sem custo)")
    p.add_argument(
        "--semantic", action="store_true", help="mede também embeddings e híbrido (extra [embeddings])"
    )
    p.set_defaults(fn=cmd_eval)

    p = sub.add_parser("serve", help="API HTTP e interface web dos portões (precisa do extra [api])")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT") or 8000))
    p.add_argument(
        "--demo",
        action="store_true",
        help="demonstração pública: sem token, sem custo, uma sessão isolada por visitante (ou MEMORIA_DEMO=1)",
    )
    p.add_argument("--stub", action="store_true", help="adaptadores de mentira (demonstração)")
    p.add_argument(
        "--agents", nargs="?", const="", default=None, metavar="PROVEDOR", help="liga os agentes de LLM"
    )
    p.add_argument("--visual-review", action="store_true")
    p.add_argument("--youtube-live", action="store_true", help="envio real ao YouTube (sempre privado)")
    p.add_argument("--meta-live", action="store_true", help="publicação real no Instagram (pública na hora)")
    p.add_argument("--images", choices=("fake", "gemini"), default=None, help="gera as imagens por API")
    p.add_argument("--retriever", choices=RETRIEVERS, default="bm25", help="busca do agente de fatos")
    p.set_defaults(fn=cmd_serve)

    p = sub.add_parser("recortar", help="recorta o fundo verde de uma figurinha (PNG com transparência)")
    p.add_argument("entrada")
    p.add_argument("saida")
    p.set_defaults(fn=cmd_recortar)

    p = sub.add_parser("meta-check", help="confere token e conta do Instagram sem publicar nada")
    p.set_defaults(fn=cmd_meta_check)

    p = sub.add_parser("youtube-auth", help="obtém o refresh token do YouTube (abre o navegador; uma vez)")
    p.set_defaults(fn=cmd_youtube_auth)

    args = ap.parse_args(argv)
    if args.cmd in ("status", "events", "report", "eval", "search", "meta-check", "youtube-auth", "recortar"):
        args.stub = False
    try:
        if getattr(args, "retriever", "bm25") != "bm25":
            retriever_factory(args.retriever)  # sem o extra, avisa antes de começar
        return args.fn(args)
    except EmbeddingsUnavailable as exc:
        print(exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
