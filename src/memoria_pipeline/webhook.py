"""Aviso de saída: quando um trabalho termina (portão aberto, fim, falha), o servidor faz um POST JSON num endereço
configurado pelo operador (n8n, Slack, qualquer receptor).

- O endereço vem do ambiente (`MEMORIA_WEBHOOK_URL`), nunca de uma requisição: quem chama a API não escolhe para onde
  o servidor envia dados. Só `http` e `https`.
- Com `MEMORIA_WEBHOOK_TOKEN`, vai também `Authorization: Bearer <token>` (serve ao "Header Auth" do nó Webhook do n8n).
- Com `MEMORIA_WEBHOOK_SECRET`, o corpo vai assinado: `X-Memoria-Signature: sha256=<HMAC-SHA256 do corpo>`.
- Falha de entrega nunca derruba o trabalho: devolve o erro para quem chamou registrar.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.request
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

Notifier = Callable[[dict[str, Any]], None]
TIMEOUT_SECONDS = 5


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify(body: bytes, header: str, secret: str) -> bool:
    """Do lado do receptor: confere a assinatura em tempo constante."""
    return hmac.compare_digest(header.encode(), sign(body, secret).encode())


def make_notifier(url: str, secret: str | None = None, token: str | None = None) -> Notifier:
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError(f"MEMORIA_WEBHOOK_URL precisa ser http(s): {url!r}")

    def notify(payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        headers = {"Content-Type": "application/json", "User-Agent": "memoria-pipeline"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if secret:
            headers["X-Memoria-Signature"] = sign(body, secret)
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            resp.read(1024)

    return notify


def notifier_from_env() -> Notifier | None:
    url = os.environ.get("MEMORIA_WEBHOOK_URL")
    if not url:
        return None
    return make_notifier(
        url, os.environ.get("MEMORIA_WEBHOOK_SECRET") or None, os.environ.get("MEMORIA_WEBHOOK_TOKEN") or None
    )
