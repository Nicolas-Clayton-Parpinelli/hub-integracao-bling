#!/usr/bin/env bash
# Teste de ponta a ponta com o docker compose no ar e ERP_BACKEND=mock:
# 1-4: login OAuth2 completo no Bling falso, do jeito que um navegador faria;
# 5-6: compra na loja, que vira pedido no hub e no Bling falso.
set -euo pipefail

HUB=http://localhost:8000
BLING=http://localhost:8001
LOJA=http://localhost:8002

autorizar=$(curl -sf -o /dev/null -w '%{redirect_url}' "$HUB/bling/login")
echo "1. /bling/login redirecionou para: ${autorizar%%\?*}"
state=$(python3 -c "import sys,urllib.parse as u; print(u.parse_qs(u.urlparse(sys.argv[1]).query)['state'][0])" "$autorizar")

curl -sf "$autorizar" | grep -q "Autorizar"
callback=$(curl -sf -o /dev/null -w '%{redirect_url}' -X POST --data-urlencode "state=$state" "$BLING/Api/v3/oauth/authorize/aprovar")
echo "2. Bling falso aprovou e devolveu para: ${callback%%\?*}"

curl -sf "$callback" | grep -q "Bling conectado"
echo "3. Callback trocou o code pelos tokens"

curl -sf "$HUB/bling/status" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d['conectado'], d; print('4. /bling/status:', d)"

destino=$(curl -sf -o /dev/null -w '%{redirect_url}' -X POST "$LOJA/checkout" \
  --data-urlencode "qtd_TESTE-CANECA=2" --data-urlencode "nome=Cliente CI" \
  --data-urlencode "email=ci@exemplo.com" --data-urlencode "documento=12345678909")
curl -sf "$destino" | grep -q "Pedido entregue ao hub"
echo "5. Loja fechou a compra e o hub confirmou: $destino"

curl -sf "$HUB/pedidos" | python3 -c "
import json, sys
p = json.load(sys.stdin)[0]
assert p['status'] == 'enviado' and p['erp_pedido_id'], p
print('6. Pedido', p['id_externo'], 'criado no Bling falso com id', p['erp_pedido_id'])"
