"""Compilador determinístico: spec de cenas validada -> projeto HyperFrames (HTML + GSAP).

Sem LLM e sem aleatoriedade: a mesma spec e o mesmo `timing.json` geram sempre os mesmos arquivos.
Cada cena vira uma sub-composição com uma timeline GSAP pausada (seek-safe); o `index.html` as encadeia.
"""

from __future__ import annotations

import html
import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from .layout import CAPTION_ZONE, MARGIN_X, H, W, place
from .scenes import Asset, ChapterScenes, ResolvedScene, Timing, validate_scenes
from .validators import blocking

GSAP = "https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"
HYPERFRAMES = "hyperframes@0.10.52"
TONES = {  # fundo, texto, destaque, alerta
    "noite": ("#15120e", "#f2e8d5", "#e8c27a", "#e0493c"),
    "papel": ("#efe6d2", "#1e1b16", "#8a5a3a", "#a8261d"),
    "terra": ("#3a2415", "#f2e8d5", "#e8c27a", "#ff6a4d"),
    "vermelho": ("#8e1f19", "#fff6e8", "#ffd27a", "#ffffff"),
}
FONT = '"League Gothic", sans-serif'  # mapeada pelo renderizador: dispensa @font-face
ICON_SVG = {
    "bus": '<rect x="30" y="70" width="340" height="190" rx="28" fill="none" stroke="currentColor" stroke-width="18"/>'
    '<rect x="62" y="104" width="120" height="70" fill="currentColor"/><rect x="218" y="104" width="120" height="70" fill="currentColor"/>'
    '<circle cx="110" cy="290" r="34" fill="currentColor"/><circle cx="290" cy="290" r="34" fill="currentColor"/>',
    "key": '<circle cx="130" cy="200" r="86" fill="none" stroke="currentColor" stroke-width="30"/>'
    '<path d="M216 200 H370 V250 M320 200 V250" fill="none" stroke="currentColor" stroke-width="30" stroke-linecap="round"/>',
    "arrow": '<path d="M30 200 H350 M250 100 L360 200 L250 300" fill="none" stroke="currentColor" stroke-width="34" stroke-linecap="round" stroke-linejoin="round"/>',
    "coin": '<circle cx="200" cy="200" r="150" fill="none" stroke="currentColor" stroke-width="22"/>'
    '<text x="200" y="262" font-size="190" text-anchor="middle" fill="currentColor" font-family="Impact,sans-serif">$</text>',
    "calendar": '<rect x="50" y="80" width="300" height="270" rx="20" fill="none" stroke="currentColor" stroke-width="20"/>'
    '<path d="M50 160 H350 M130 40 V110 M270 40 V110" stroke="currentColor" stroke-width="20" stroke-linecap="round"/>',
    "road": '<path d="M140 360 L190 40 H210 L260 360 Z" fill="none" stroke="currentColor" stroke-width="20" stroke-linejoin="round"/>'
    '<path d="M200 70 V120 M200 160 V220 M200 260 V320" stroke="currentColor" stroke-width="14" stroke-linecap="round"/>',
}
CAMERAS = {  # (escala inicial, final, x inicial, x final)
    "none": (1.0, 1.0, 0, 0),
    "zoom_in": (1.0, 1.12, 0, 0),
    "zoom_out": (1.12, 1.0, 0, 0),
    "pan_left": (1.1, 1.1, 40, -40),
    "pan_right": (1.1, 1.1, -40, 40),
}


@dataclass
class CompileResult:
    files: list[str]
    scenes: list[dict]


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def _scene_html(rs: ResolvedScene, assets: dict[str, Asset], video_h: int = H) -> str:
    sc = rs.scene
    bg, fg, accent, alert = TONES[sc.background.tone]
    dur = round(rs.duration, 3)
    placed = {
        p.index: p for p in place([(b.beat.kind, b.beat.text) for b in rs.beats]) if p.index < len(rs.beats)
    }
    scale0, scale1, x0, x1 = CAMERAS[sc.camera]

    layers = [
        f'<div id="{sc.id}-bg" data-layout-allow-overflow style="position:absolute;inset:-60px;background:{bg}"></div>'
    ]
    if sc.background.kind in ("photo", "illustration"):
        asset = assets[sc.background.asset]
        layers[0] = (
            f'<div id="{sc.id}-bg" data-layout-allow-overflow style="position:absolute;inset:-60px;background:{bg} url(assets/img/{_e(Path(asset.file).name)}) center/cover"></div>'
            f'<div style="position:absolute;inset:0;background:linear-gradient(90deg,rgba(10,8,6,.82),rgba(10,8,6,.35) 60%,rgba(10,8,6,.1))"></div>'
        )
    items, tweens = [], []
    for n, rb in enumerate(rs.beats):
        b, p, t = rb.beat, placed[n], round(rb.t - rs.start, 3)
        eid = f"{sc.id}-b{n + 1}"
        color = {"none": fg, "accent": accent, "alert": alert}[b.emphasis]
        if b.kind in ("text", "number", "stamp"):
            style = f"left:{p.x}px;top:{p.y}px;font-size:{p.font}px;color:{color};"
            cls = "a-el " + {"text": "a-text", "number": "a-num", "stamp": "a-stamp"}[b.kind]
            if b.kind == "stamp":
                style += f"border:8px solid {color};padding:0 30px;"
            items.append(f'<div id="{eid}" class="{cls}" style="{style}">{_e(b.text)}</div>')
            fx = "stamp" if b.kind == "stamp" else ("hold" if t <= 0.05 else "key")
        else:
            inner = (
                ICON_SVG[b.asset]
                if b.kind == "icon"
                else f'<img src="assets/img/{_e(Path(assets[b.asset].file).name)}" alt="" style="width:100%;height:100%;object-fit:contain">'
            )
            wrap = (
                f'<svg viewBox="0 0 400 400" width="100%" height="100%">{inner}</svg>'
                if b.kind == "icon"
                else inner
            )
            items.append(
                f'<div id="{eid}" class="a-el" style="left:{p.x}px;top:{p.y}px;width:{p.w}px;height:{p.h}px;color:{color}">{wrap}</div>'
            )
            fx = "sticker"
        tweens.append(f'A.{fx}("#{eid}", {t});')
    if sc.caption:
        items.append(
            f'<div id="{sc.id}-cap" class="a-cap" style="left:{MARGIN_X}px;top:{video_h - CAPTION_ZONE + 40}px;color:{fg}">{_e(sc.caption)}</div>'
        )
    camera = (
        f'tl.fromTo("#{sc.id}-bg", {{ scale: {scale0}, x: {x0} }}, {{ scale: {scale1}, x: {x1}, duration: {dur}, ease: "none" }}, 0);'
        if sc.camera != "none"
        else ""
    )
    return f"""<!DOCTYPE html>
<html>
  <head><meta charset="UTF-8"></head>
  <body>
    <template>
      <style>
        .a-el {{ position: absolute; opacity: 0; white-space: nowrap; font-family: {FONT}; text-transform: uppercase; line-height: 1.05; }}
        .a-stamp {{ display: inline-block; letter-spacing: .06em; }}
        .a-cap {{ position: absolute; font-family: Inter, sans-serif; font-size: 26px; letter-spacing: .06em; opacity: .85; }}
      </style>
      <div id="root" data-composition-id="{sc.id}" data-width="{W}" data-height="{video_h}" data-duration="{dur}">
        <div id="{sc.id}-all" style="position:absolute;inset:0;overflow:hidden">
          {layers[0]}
          {chr(10).join("          " + i for i in items)}
        </div>
      </div>
      <script>
        (() => {{
          const tl = gsap.timeline({{ paused: true }});
          const A = {{
            key: (s, t) => {{ tl.set(s, {{ opacity: 0 }}, 0); tl.fromTo(s, {{ opacity: 0, scale: 1.08, filter: "blur(10px)" }}, {{ opacity: 1, scale: 1, filter: "blur(0px)", duration: 0.45, ease: "power2.out", immediateRender: false }}, t); }},
            hold: (s, t) => {{ tl.set(s, {{ opacity: 1 }}, 0); }},
            stamp: (s, t) => {{ tl.set(s, {{ opacity: 1 }}, t); tl.fromTo(s, {{ scale: 1.3, rotation: -5 }}, {{ scale: 1, rotation: -2, duration: 0.2, ease: "power4.out", immediateRender: false }}, t); }},
            sticker: (s, t) => {{ tl.set(s, {{ opacity: 0 }}, 0); tl.set(s, {{ opacity: 1 }}, t); tl.fromTo(s, {{ scale: 1.5, rotation: -14 }}, {{ scale: 1, rotation: -4, duration: 0.42, ease: "back.out(2.2)", immediateRender: false }}, t); }},
          }};
          {camera}
          {chr(10).join("          " + t for t in tweens)}
          window.__timelines["{sc.id}"] = tl;
        }})();
      </script>
    </template>
  </body>
</html>
"""


def compile_chapter(
    spec: ChapterScenes,
    timing: Timing,
    assets: dict[str, Asset],
    fatos_md: str,
    out_dir: Path,
    asset_root: Path | None = None,
    narration: Path | None = None,
) -> CompileResult:
    """Valida de novo (o compilador nunca confia na spec) e escreve o projeto em `out_dir`."""
    resolved, issues = validate_scenes(spec, timing, fatos_md, assets)
    if blocking(issues):
        raise ValueError("spec inválida:\n" + "\n".join(i.line() for i in blocking(issues)))

    comps = out_dir / "compositions"
    comps.mkdir(parents=True, exist_ok=True)
    files: list[str] = []
    used = {
        a
        for rs in resolved
        for a in ([rs.scene.background.asset] if rs.scene.background.kind != "solid" else [])
    }
    used |= {b.beat.asset for rs in resolved for b in rs.beats if b.beat.kind == "sticker"}
    if used and asset_root is not None:
        (out_dir / "assets" / "img").mkdir(parents=True, exist_ok=True)
        for aid in sorted(used):
            src = asset_root / assets[aid].file
            dst = out_dir / "assets" / "img" / Path(assets[aid].file).name
            shutil.copyfile(src, dst)
            files.append(str(dst.relative_to(out_dir)).replace("\\", "/"))

    plan, rows = [], []
    for k, rs in enumerate(resolved):
        name = f"compositions/{rs.scene.id}.html"
        (out_dir / name).write_text(_scene_html(rs, assets), encoding="utf-8")
        files.append(name)
        rows.append(
            f'      <div id="el-{rs.scene.id}" data-composition-id="{rs.scene.id}" data-composition-src="{name}" '
            f'data-start="{rs.start:.3f}" data-duration="{rs.duration:.3f}" data-track-index="1" data-width="{W}" data-height="{H}"></div>'
        )
        plan.append(
            {
                "cena": rs.scene.id,
                "inicio": round(rs.start, 3),
                "fim": round(rs.end, 3),
                "elementos": [
                    {"em": round(b.t, 3), "tipo": b.beat.kind, "texto": b.beat.text} for b in rs.beats
                ],
            }
        )
    audio = ""
    if narration is not None and narration.exists():
        (out_dir / "assets").mkdir(exist_ok=True)
        shutil.copyfile(narration, out_dir / "assets" / "narracao.wav")
        files.append("assets/narracao.wav")
        audio = f'      <audio id="narracao" src="assets/narracao.wav" data-start="0" data-duration="{timing.duracao:.3f}" data-track-index="0" data-volume="1"></audio>\n'
    index = f"""<!doctype html>
<html lang="pt-BR">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={W}, height={H}" />
    <script src="{GSAP}"></script>
    <style>
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ width: {W}px; height: {H}px; overflow: hidden; background: #000; }}
      #root {{ position: relative; width: 100%; height: 100%; overflow: hidden; }}
      [data-composition-id="main"] > div[data-composition-src] {{ position: absolute; inset: 0; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{timing.duracao:.3f}" data-width="{W}" data-height="{H}">
{chr(10).join(rows)}
{audio}    </div>
    <script>
      window.__timelines = window.__timelines || {{}};
      window.__timelines["main"] = gsap.timeline({{ paused: true }});
    </script>
  </body>
</html>
"""
    (out_dir / "index.html").write_text(index, encoding="utf-8")
    cfg = {
        "hyperframes.json": {
            "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
            "paths": {"blocks": "compositions", "components": "compositions/components", "assets": "assets"},
        },
        "meta.json": {"id": f"cap{spec.chapter}", "name": f"cap{spec.chapter}"},
        "package.json": {
            "name": f"cap{spec.chapter}",
            "private": True,
            "type": "module",
            "scripts": {
                "check": f"npx --yes {HYPERFRAMES} check",
                "render": f"npx --yes {HYPERFRAMES} render",
            },
        },
        "plano.json": plan,
    }
    for fname, content in cfg.items():
        (out_dir / fname).write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        files.append(fname)
    files.append("index.html")
    return CompileResult(sorted(files), plan)
