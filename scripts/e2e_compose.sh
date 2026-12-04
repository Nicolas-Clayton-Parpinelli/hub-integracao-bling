#!/usr/bin/env bash
# Teste de ponta a ponta com o docker compose no ar e ERP_BACKEND=mock:
# login OAuth2 completo no Bling falso, do jeito que um navegador faria.
set -euo pipefail

HUB=http://localhost:8000
BLING=http://localhost:8001

autorizar=$(curl -sf -o /dev/null -w '%{redirect_url}' "$HUB/bling/login")
echo "1. /bling/login redirecionou para: ${autorizar%%\?*}"
state=$(python3 -c "import sys,urllib.parse as u; print(u.parse_qs(u.urlparse(sys.argv[1]).query)['state'][0])" "$autorizar")

curl -sf "$autorizar" | grep -q "Autorizar"
callback=$(curl -sf -o /dev/null -w '%{redirect_url}' -X POST --data-urlencode "state=$state" "$BLING/Api/v3/oauth/authorize/aprovar")
echo "2. Bling falso aprovou e devolveu para: ${callback%%\?*}"

curl -sf "$callback" | grep -q "Bling conectado"
echo "3. Callback trocou o code pelos tokens"

curl -sf "$HUB/bling/status" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d['conectado'], d; print('4. /bling/status:', d)"
