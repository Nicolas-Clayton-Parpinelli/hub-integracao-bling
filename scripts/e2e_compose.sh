#!/usr/bin/env bash
# Teste de ponta a ponta com o docker compose no ar e ERP_BACKEND=mock:
# 1-4: login OAuth2 completo no Bling falso, do jeito que um navegador faria;
# 5-6: compra na loja; o worker da fila cria o pedido no Bling falso;
# 7:   com o modo caos ligado (500 e 429), a fila tenta de novo e se recupera sozinha.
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

esperar_enviado() {  # espera o worker: até 60 s
  local id_externo=$1
  for _ in $(seq 1 60); do
    if curl -sf "$HUB/pedidos" | python3 -c "
import json, sys
p = next(p for p in json.load(sys.stdin) if p['id_externo'] == sys.argv[1])
sys.exit(0 if p['status'] == 'enviado' else 1)" "$id_externo"; then
      return 0
    fi
    sleep 1
  done
  echo "Pedido $id_externo não foi enviado em 60 s"; curl -s "$HUB/pedidos"; return 1
}

esperar_enviado LOJA-000001
echo "6. Worker criou LOJA-000001 no Bling falso"

curl -sf -X POST "$BLING/_caos" -H "Content-Type: application/json" -d '{"proximas": [500, 429]}' >/dev/null
curl -sf -o /dev/null -X POST "$LOJA/checkout" --data-urlencode "qtd_TESTE-CAM-P=1" --data-urlencode "nome=Cliente CI"
esperar_enviado LOJA-000002
pid=$(curl -sf "$HUB/pedidos" | python3 -c "import json,sys; print(next(p['id'] for p in json.load(sys.stdin) if p['id_externo']=='LOJA-000002'))")
curl -sf "$HUB/pedidos/$pid" | python3 -c "
import json, sys
tipos = [e['tipo'] for e in json.load(sys.stdin)['eventos']]
falhas = [t for t in tipos if t.startswith('falha_')]
assert falhas == ['falha_temporario', 'falha_limite'], tipos
print('7. Com 500 e 429 de propósito, a fila tentou de novo e enviou:', ' -> '.join(tipos))"
