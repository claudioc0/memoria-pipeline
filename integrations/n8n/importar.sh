#!/bin/sh
# Roda dentro do container do n8n: cria as três credenciais a partir do ambiente, importa e publica os fluxos.
# Pode repetir: os ids são fixos, então atualiza em vez de duplicar. Reinicie o n8n depois: em execução, ele leva
# alguns segundos para ativar os webhooks, e um aviso nesse intervalo se perde (404).
set -eu
: "${MEMORIA_API_TOKEN:?}" "${MEMORIA_WEBHOOK_TOKEN:?}"
umask 077
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
cat > "$tmp" <<JSON
[
  {"id": "memoriaWebhook01", "name": "Memoria webhook token", "type": "httpHeaderAuth",
   "data": {"name": "Authorization", "value": "Bearer ${MEMORIA_WEBHOOK_TOKEN}"}},
  {"id": "memoriaApiToken1", "name": "Memoria API token", "type": "httpHeaderAuth",
   "data": {"name": "Authorization", "value": "Bearer ${MEMORIA_API_TOKEN}"}},
  {"id": "memoriaSmtp00001", "name": "SMTP", "type": "smtp",
   "data": {"user": "", "password": "", "host": "${SMTP_HOST:-mailpit}", "port": ${SMTP_PORT:-1025},
            "secure": false, "disableStartTls": true}}
]
JSON
n8n import:credentials --input="$tmp"
for flow in novo-video:memoriaNovoVideo aviso-portao:memoriaAvisoPort; do
  n8n import:workflow --input="/fluxos/${flow%%:*}.json"
  n8n publish:workflow --id="${flow##*:}"
done
