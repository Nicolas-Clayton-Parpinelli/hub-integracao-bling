#!/usr/bin/env bash
# Teste de ponta a ponta com o docker compose no ar e ERP_BACKEND=mock:
# 1-4: login OAuth2 completo no Bling falso, do jeito que um navegador faria;
# 5-6: compra na loja; o worker da fila cria o pedido no Bling falso;
# 7:   com o modo caos ligado (500 e 429), a fila tenta de novo e se recupera sozinha;
# 8:   o Bling falso entrega cada aviso 50 vezes: o hub guarda 1 e descarta 49;
# 9:   estoque: o Bling não baixa pedido em aberto, e mesmo assim a loja não "devolve" as vendas;
# 10:  reconciliação: loja mexida por fora volta sozinha; estoque que subiu no Bling sem aviso
#      espera aprovação, uma compra no meio não fura a trava, e a aprovação aplica;
# 11:  painel: login, CSRF, descartados na tela, botão de caos e métricas gravadas;
# 12:  cancelamento: a loja cancela, devolve à vitrine, e o hub cancela o pedido no Bling falso.
set -euo pipefail

contem() {  # baixa a página inteira antes de procurar (um "curl | grep -q" quebra com pipefail)
  local pagina
  pagina=$(curl -sf "$1")
  grep -q "$2" <<<"$pagina"
}

HUB=http://localhost:8000
BLING=http://localhost:8001
LOJA=http://localhost:8002
ADMIN_TOKEN=$(grep -E '^ADMIN_TOKEN=' .env | cut -d= -f2-)
ADM="X-Admin-Token: $ADMIN_TOKEN"  # /pedidos mostra dados do cliente: só com o token

# Só quem entrou no painel conecta o Bling, e o callback confere o cookie de quem começou.
JAR=$(mktemp)
curl -sf -o /dev/null -c "$JAR" -X POST "$HUB/painel/entrar" --data-urlencode "token=$ADMIN_TOKEN"
autorizar=$(curl -sf -o /dev/null -b "$JAR" -c "$JAR" -w '%{redirect_url}' "$HUB/bling/login")
echo "1. /bling/login redirecionou para: ${autorizar%%\?*}"
state=$(python3 -c "import sys,urllib.parse as u; print(u.parse_qs(u.urlparse(sys.argv[1]).query)['state'][0])" "$autorizar")

contem "$autorizar" "Autorizar"
callback=$(curl -sf -o /dev/null -w '%{redirect_url}' -X POST --data-urlencode "state=$state" "$BLING/Api/v3/oauth/authorize/aprovar")
echo "2. Bling falso aprovou e devolveu para: ${callback%%\?*}"

pagina=$(curl -sf -b "$JAR" -c "$JAR" "$callback")
case "$pagina" in *"Bling conectado"*) ;; *) echo "callback falhou: $pagina"; exit 1 ;; esac
echo "3. Callback trocou o code pelos tokens"

curl -sf -H "$ADM" "$HUB/bling/status" | python3 -c "import json,sys; d=json.load(sys.stdin); assert d['conectado'], d; print('4. /bling/status:', d)"

destino=$(curl -sf -o /dev/null -w '%{redirect_url}' -X POST "$LOJA/checkout" \
  --data-urlencode "qtd_TESTE-CANECA=2" --data-urlencode "nome=Cliente CI" \
  --data-urlencode "email=ci@exemplo.com" --data-urlencode "documento=12345678909")
contem "$destino" "Pedido entregue ao hub"
echo "5. Loja fechou a compra e o hub confirmou: $destino"

esperar_enviado() {  # espera o worker: até 60 s
  local id_externo=$1
  for _ in $(seq 1 60); do
    if curl -sf -H "$ADM" "$HUB/pedidos" | python3 -c "
import json, sys
p = next(p for p in json.load(sys.stdin) if p['id_externo'] == sys.argv[1])
sys.exit(0 if p['status'] == 'enviado' else 1)" "$id_externo"; then
      return 0
    fi
    sleep 1
  done
  echo "Pedido $id_externo não foi enviado em 60 s"; curl -s -H "$ADM" "$HUB/pedidos"; return 1
}

esperar_enviado LOJA-000001
echo "6. Worker criou LOJA-000001 no Bling falso"

esperar_fila_vazia() {  # o worker também relê os avisos do Bling; o caos só vale com a fila parada
  for _ in $(seq 1 60); do
    if curl -sf -H "$ADM" "$HUB/fila" | python3 -c "
import json, sys
f = json.load(sys.stdin)
sys.exit(0 if f['pendente'] == 0 and f['executando'] == 0 else 1)"; then
      return 0
    fi
    sleep 1
  done
  echo "A fila não esvaziou em 60 s"; curl -s -H "$ADM" "$HUB/fila"; return 1
}

esperar_fila_vazia

curl -sf -X POST "$BLING/_caos" -H "Content-Type: application/json" -d '{"proximas": [500, 429]}' >/dev/null
curl -sf -o /dev/null -X POST "$LOJA/checkout" --data-urlencode "qtd_TESTE-CAM-P=1" --data-urlencode "nome=Cliente CI"
esperar_enviado LOJA-000002
pid=$(curl -sf -H "$ADM" "$HUB/pedidos" | python3 -c "import json,sys; print(next(p['id'] for p in json.load(sys.stdin) if p['id_externo']=='LOJA-000002'))")
curl -sf -H "$ADM" "$HUB/pedidos/$pid" | python3 -c "
import json, sys
tipos = [e['tipo'] for e in json.load(sys.stdin)['eventos']]
falhas = [t for t in tipos if t.startswith('falha_')]
assert falhas and set(falhas) <= {'falha_temporario', 'falha_limite'}, tipos
assert 'enviado' in tipos, tipos
print('7. Com 500 e 429 de propósito, a fila tentou de novo e enviou:', ' -> '.join(tipos))"

resumo() { curl -sf -H "$ADM" "$HUB/webhooks/resumo"; }
esperar_avisos_entregues() {  # o Bling falso entrega em segundo plano: espera esvaziar
  for _ in $(seq 1 30); do
    [ "$(curl -sf "$BLING/_webhooks" | python3 -c "import json,sys; print(json.load(sys.stdin)['pendentes'])")" = "0" ] && return 0
    sleep 1
  done
  echo "O Bling falso ainda tinha avisos para entregar depois de 30 s"; return 1
}
esperar_avisos_entregues  # nenhum aviso do pedido anterior pode cair na contagem abaixo
esperar_fila_vazia
antes=$(resumo)
curl -sf -X POST "$BLING/_caos" -H "Content-Type: application/json" -d '{"duplicar_webhooks": 50}' >/dev/null
curl -sf -o /dev/null -X POST "$LOJA/checkout" --data-urlencode "qtd_TESTE-CANECA=1" --data-urlencode "nome=Cliente CI"
esperar_enviado LOJA-000003
for _ in $(seq 1 30); do  # os avisos saem do Bling falso em segundo plano
  depois=$(resumo)
  if python3 -c "
import json, sys
a, d = json.loads(sys.argv[1]), json.loads(sys.argv[2])
sys.exit(0 if d['unicos'] - a['unicos'] >= 1 and d['descartados_por_duplicidade'] - a['descartados_por_duplicidade'] >= 49 else 1)" "$antes" "$depois"; then
    break
  fi
  sleep 1
done
python3 -c "
import json, sys
a, d = json.loads(sys.argv[1]), json.loads(sys.argv[2])
unicos = d['unicos'] - a['unicos']
descartados = d['descartados_por_duplicidade'] - a['descartados_por_duplicidade']
# Pedido em aberto não baixa estoque no Bling: a compra gera 1 aviso (order.created).
assert (unicos, descartados) == (1, 49), (unicos, descartados)
print(f'8. Bling falso mandou 1 aviso x 50 cópias: hub guardou {unicos} e descartou {descartados}')" "$antes" "$depois"
curl -sf -X DELETE "$BLING/_caos" >/dev/null

esperar_fila_vazia
curl -sf -H "$ADM" "$HUB/estoque" | python3 -c "
import json, sys
e = {x['sku']: x for x in json.load(sys.stdin)}
# Vendas: 2 + 1 canecas e 1 camiseta, todos pedidos em aberto (o Bling falso não baixou).
assert e['TESTE-CANECA']['saldo_erp'] == '25.000' and e['TESTE-CANECA']['disponivel'] == 22, e['TESTE-CANECA']
assert e['TESTE-CAM-P']['saldo_erp'] == '12.000' and e['TESTE-CAM-P']['disponivel'] == 11, e['TESTE-CAM-P']
print('9. Estoque: Bling com 25 e 12, pedidos em aberto reservados -> loja com 22 e 11')"
contem "$LOJA/" "22 em estoque"
contem "$LOJA/" "11 em estoque"

# --- 10. reconciliação ------------------------------------------------------------------
admin() { curl -sf -H "X-Admin-Token: $ADMIN_TOKEN" -H "Content-Type: application/json" "$@"; }

esperar_fila_vazia
# Por fora: alguém põe 40 canecas direto no banco da loja; e o Bling ganha 8 camisetas sem aviso.
docker compose exec -T db psql -q -U hub -d hub \
  -c "UPDATE loja_produtos SET estoque = 40 WHERE sku = 'TESTE-CANECA'" >/dev/null
curl -sf -X POST "$BLING/_estoque_sem_aviso" -H "Content-Type: application/json" \
  -d '{"codigo": "TESTE-CAM-P", "saldo": 20}' >/dev/null

rodada=$(admin -X POST "$HUB/reconciliacao" -d '{"nome": "CI"}' | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
for _ in $(seq 1 60); do
  [ "$(curl -sf -H "$ADM" "$HUB/reconciliacao/$rodada" | python3 -c "import json,sys; print(json.load(sys.stdin)['situacao'])")" = "concluida" ] && break
  sleep 1
done
pendente=$(curl -sf -H "$ADM" "$HUB/reconciliacao/$rodada" | python3 -c "
import json, sys
r = json.load(sys.stdin)
assert r['situacao'] == 'concluida', r
d = {(x['sku'], x['campo']): x for x in r['divergencias']}
caneca, camiseta = d[('TESTE-CANECA', 'estoque')], d[('TESTE-CAM-P', 'estoque')]
assert caneca['acao'] == 'corrigido' and caneca['origem_provavel'] == 'loja_alterada_por_fora', caneca
assert camiseta['acao'] == 'pendente' and camiseta['origem_provavel'] == 'erp_mudou_sem_aviso', camiseta
assert set(d) == {('TESTE-CANECA', 'estoque'), ('TESTE-CAM-P', 'estoque')}, d
print(camiseta['id'])")
contem "$LOJA/" "22 em estoque"
contem "$LOJA/" "11 em estoque"
echo "10a. Reconciliação: caneca 40 -> 22 sozinha; camiseta (Bling 20) espera aprovação, loja segue 11"

curl -sf -o /dev/null -X POST "$LOJA/checkout" --data-urlencode "qtd_TESTE-CAM-P=1" --data-urlencode "nome=Cliente CI"
esperar_enviado LOJA-000004
esperar_fila_vazia
contem "$LOJA/" "10 em estoque"  # sem a trava, o recálculo da compra subiria para 20 - 2 = 18
echo "10b. Compra durante a pendência: a loja desceu para 10 e não subiu sem aprovação"

admin -X POST "$HUB/reconciliacao/divergencias/$pendente/aprovar" -d '{"nome": "CI"}' >/dev/null
esperar_fila_vazia
contem "$LOJA/" "18 em estoque"
echo "10c. Aprovado por CI: a loja foi para 20 - 2 pedidos em aberto = 18"

# --- 11. painel de saúde ----------------------------------------------------------------
[ "$(curl -s -o /dev/null -w '%{http_code}' "$HUB/painel")" = "303" ]  # sem login: vai entrar
curl -sf -o /dev/null -c "$JAR" -X POST "$HUB/painel/entrar" --data-urlencode "token=$ADMIN_TOKEN"
painel=$(curl -sf -b "$JAR" "$HUB/painel")
descartados=$(curl -sf -H "$ADM" "$HUB/webhooks/resumo" | python3 -c "import json,sys; print(json.load(sys.stdin)['descartados_por_duplicidade'])")
echo "$painel" | grep -q "Descartados por duplicidade</span><strong>$descartados</strong>"
CSRF=$(echo "$painel" | grep -o 'name="csrf" value="[0-9a-f]*"' | head -1 | cut -d'"' -f4)
[ "$(curl -s -o /dev/null -w '%{http_code}' -b "$JAR" -X POST "$HUB/painel/caos/limite")" = "403" ]
curl -sf -o /dev/null -b "$JAR" -X POST "$HUB/painel/caos/limite" --data-urlencode "csrf=$CSRF"
taxa() { curl -sf "$BLING/_caos" | python3 -c "import json,sys; print(float(json.load(sys.stdin)['taxa_429']))"; }
[ "$(taxa)" = "0.5" ]
curl -sf -o /dev/null -b "$JAR" -X POST "$HUB/painel/caos/normal" --data-urlencode "csrf=$CSRF"
[ "$(taxa)" = "0.0" ]
echo "11a. Painel: fechado sem login; mostra os $descartados descartados; caos só com CSRF"

limites=0
for _ in $(seq 1 30); do  # as métricas são gravadas em lote: espera a primeira descarga
  limites=$(docker compose exec -T db psql -tA -U hub -d hub -c \
    "SELECT coalesce(sum(qtd), 0) FROM metricas_minuto WHERE origem = 'bling-falso' AND status = 429")
  [ "$limites" -gt 0 ] && break
  sleep 1
done
[ "$limites" -gt 0 ]
curl -sf -b "$JAR" "$HUB/painel" | grep -q "POST /pedidos/vendas"
echo "11b. Métricas: $limites respostas 429 do Bling falso gravadas; endpoints na tela"

# --- 12. cancelamento -------------------------------------------------------------------
caneca_na_loja() { docker compose exec -T db psql -tA -U hub -d hub -c \
  "SELECT estoque FROM loja_produtos WHERE sku = 'TESTE-CANECA'"; }
antes=$(caneca_na_loja)
destino=$(curl -sf -o /dev/null -w '%{redirect_url}' -X POST "$LOJA/checkout" \
  --data-urlencode "qtd_TESTE-CANECA=1" --data-urlencode "nome=Cliente CI")
codigo=${destino##*/pedidos/}
esperar_enviado LOJA-000005
esperar_fila_vazia
curl -sf -o /dev/null -X POST "$LOJA/pedidos/$codigo/cancelar"
contem "$LOJA/pedidos/$codigo" "Pedido cancelado"
esperar_fila_vazia
id_hub=$(curl -sf -H "$ADM" "$HUB/pedidos" | python3 -c "
import json, sys
print(next(p['id'] for p in json.load(sys.stdin) if p['id_externo'] == 'LOJA-000005'))")
curl -sf -H "$ADM" "$HUB/pedidos/$id_hub" | python3 -c "
import json, sys
p = json.load(sys.stdin)
assert p['status'] == 'cancelado', p['status']
assert 'cancelado_no_erp' in [e['tipo'] for e in p['eventos']], p['eventos']"
[ "$(caneca_na_loja)" = "$antes" ]  # a vitrine voltou (o recálculo do hub também conta)
echo "12. Cancelado na loja (caneca de volta a $antes) e no Bling falso pela fila"
rm -f "$JAR"
