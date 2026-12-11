# Runbook: o que fazer quando algo dá errado

Este é o guia de operação do hub. Cada seção começa pelo **sinal** (o que aparece no painel, no `/saude` ou no
log) e diz o que conferir e o que fazer. As decisões de projeto por trás de cada comportamento estão
nos ADRs (`docs/adr`).

Onde olhar primeiro:

| Onde | Para quê |
|---|---|
| `/painel` | Visão geral. Cada bloco fica **Tudo certo**, **Atenção** ou **Problema** |
| `GET /saude` | O mesmo resumo em JSON, sem dados de cliente, para monitor externo. Responde 503 em "problema" |
| `GET /health` | Só diz se o banco responde (é o health check do Render) |
| Logs do Render | Erros com stack trace e cada chamada ao Bling |

Todas as rotas de leitura da API pedem o cabeçalho `X-Admin-Token`. Nos exemplos abaixo,
`$HUB` é o endereço do serviço e `$ADMIN_TOKEN` é o token de admin.

---

## 1. Pedidos parados esperando login no Bling

**Sinal:** "Conexão com o Bling" está em **Problema**, com "N pedido(s) parados esperando login".
Os pedidos aparecem como `aguardando_login`.

**Causa:** o hub não tem token válido. Ou o login de 30 dias venceu sem uso, ou o Bling revogou o
acesso, ou a `TOKEN_ENCRYPTION_KEY` mudou (veja a seção 7).

**O que fazer:**

1. Entre no painel como admin e abra `/bling/login`. Autorize no Bling.
2. Pronto. As tarefas pausadas voltam sozinhas em até 5 minutos (`FILA_ESPERA_LOGIN_S`), sem gastar
   tentativa. Não é preciso reprocessar nada.

**Para não acontecer:** o painel avisa com **Atenção** depois de 20 dias sem renovar, e com
**Problema** quando faltam menos de 3 dias.

## 2. Fila de mortos

**Sinal:** o bloco "Fila" fica em **Atenção** e mostra "N tarefa(s) na fila de mortos". O pedido
aparece como `erro`.

**Causa:** uma falha que tentar de novo não resolve, ou que já passou de 8 tentativas. O motivo fica em
`/painel/fila` e na linha do tempo do pedido.

| Motivo | O que fazer |
|---|---|
| SKU não encontrado no ERP | Cadastre o produto no Bling com o mesmo código e clique em **Reprocessar** |
| Dado recusado pelo Bling (400) | Leia a mensagem do Bling, corrija o dado e reprocesse |
| Chave fora do formato | É defeito do hub: abra uma issue com o id da tarefa e não reprocesse |
| 8 tentativas com 5xx ou 429 | O Bling ficou fora por muito tempo. Confira se voltou e reprocesse |

**Reprocessar** devolve a tarefa à fila do zero. Não duplica o pedido: antes de criar, o hub procura
no Bling um pedido com o mesmo número da loja (ADR 0003).

```bash
curl -H "X-Admin-Token: $ADMIN_TOKEN" $HUB/fila/mortas
curl -X POST -H "X-Admin-Token: $ADMIN_TOKEN" $HUB/fila/tarefas/42/reprocessar
```

## 3. Tarefas atrasadas

**Sinal:** o bloco "Fila" fica em **Problema** com "N tarefa(s) vencidas há mais de 2 min".

**Causa:** o worker não está pegando trabalho. No deploy de serviço único ele é uma thread do
próprio serviço (ADR 0008).

**O que fazer:**

1. Nos logs, procure um erro de banco ou do worker logo antes do atraso começar.
2. Se o serviço acabou de acordar no Render, espere 1 minuto: a fila anda sozinha.
3. Se continuar, reinicie o serviço (Render → Manual Deploy → Restart). Tarefas presas em
   `executando` voltam sozinhas quando o lease vence (2 minutos), e o fencing impede que um worker
   antigo grave por cima do novo (ADR 0002).

## 4. Muitos 429 ou falhas do Bling

**Sinal:** o gráfico "Chamadas ao Bling por minuto" fica laranja (429) ou vermelho (5xx e sem
resposta). A tabela de endpoints mostra a taxa de falha.

**O que fazer:** na maioria das vezes, **nada**. A fila espera e tenta de novo (depois de um 429,
nunca antes de 15 s) e os pedidos chegam sozinhos. A linha do tempo mostra cada tentativa.

Aja só se:

- **o vermelho durar mais de 30 minutos:** veja nos logs se o Bling responde e acompanhe a fila de
  mortos;
- **o 429 for constante:** outro sistema pode estar usando a mesma conta do Bling. O limite de
  3 req/s é por conta, não por aplicativo.

## 5. Avisos do Bling (webhooks)

**Sinal:** o bloco "Avisos do Bling" fica em **Atenção** (avisos com assinatura inválida), ou o
estoque da loja para de acompanhar o Bling.

**O que fazer:**

- **Assinatura inválida:** o `client_secret` do aplicativo no Bling não bate com
  `BLING_CLIENT_SECRET`. Confira os dois.
- **Estoque parado:** o Bling **desativa o webhook** depois de muitas falhas seguidas. Reative em
  Central de Extensões → seu app → Webhooks. Depois, ponha a loja em dia:

```bash
curl -X POST -H "X-Admin-Token: $ADMIN_TOKEN" $HUB/estoque/ressincronizar
```

Aviso repetido não é problema: o hub guarda um e descarta as cópias (ADR 0004).

## 6. Divergência esperando decisão

**Sinal:** o bloco "Reconciliação" fica em **Atenção** com "N divergência(s) esperando decisão".

**Causa:** a reconciliação diária achou na loja **menos** estoque do que devia, ou um preço
diferente. Esses dois casos nunca são corrigidos sozinhos (ADR 0006).

**O que fazer:** em `/painel/reconciliacao`, leia a coluna "Detalhe" (ela mostra a conta) e a causa
provável.

- **Aprovar:** a loja recebe o valor do Bling na hora.
- **Rejeitar:** a loja fica como está.

As duas opções guardam o seu nome. Enquanto houver pendência, a loja pode **baixar** estoque, mas não subir.

## 7. Trocar segredos

| Segredo | Como trocar | Efeito |
|---|---|---|
| `ADMIN_TOKEN` | Troque no Render e faça o deploy | Todas as sessões do painel caem |
| `LOJA_WEBHOOK_SECRET` | Troque **no hub e na loja ao mesmo tempo** | Pedidos assinados com o antigo são recusados (401). A loja guarda e o botão "Reenviar" manda de novo |
| `TOKEN_ENCRYPTION_KEY` | Troque e entre de novo em `/bling/login` | O token antigo não pode mais ser lido; pedidos pausam até o login (seção 1) |
| `BLING_CLIENT_SECRET` | Gere no Bling, troque aqui e entre de novo | Igual ao anterior |

Com `AMBIENTE=producao`, o serviço **se recusa a subir** se algum segredo estiver fraco, e o log diz
qual.

## 8. Deploy e volta atrás

- **Deploy:** o Render não publica sozinho (autoDeploy desligado). Depois do merge no `main`, use
  **Manual Deploy → Deploy latest commit**. As migrações rodam na subida (`alembic upgrade head`).
- **Conferir:** `/health` responde `ok`, `/saude` não está em "problema", e a loja lista o catálogo.
- **Voltar atrás:** em Deploys, escolha o deploy anterior e clique em **Rollback**. Isso só funciona
  se **nenhuma migração nova** entrou entre os dois deploys. O comando de subida roda
  `alembic upgrade head`, e o código antigo não conhece a revisão nova do banco, então o serviço
  não sobe. Algumas migrações também criam colunas obrigatórias que o código antigo não preenche
  (a 0009, por exemplo). Se houve migração, corrija para frente com um novo deploy. Para descobrir:
  `git diff --stat <commit antigo> <commit novo> -- migrations/`.

## 9. Banco cheio ou lento

- **Retenção automática:** tarefas concluídas somem depois de 7 dias, e avisos já processados depois
  de 30, e as métricas por minuto depois de 7. Pedidos e eventos de pedido **nunca** são apagados.
- **Conexões:** o pooler grátis do Supabase tem poucas conexões. Se aparecer "too many connections",
  reduza `DB_POOL_SIZE` e `DB_MAX_OVERFLOW`.
- **Para inspecionar a fila com SQL:**

```sql
SELECT tipo, status, count(*) FROM tarefas GROUP BY 1, 2 ORDER BY 1, 2;
SELECT id, tipo, chave, tentativas, ultimo_erro FROM tarefas WHERE status = 'morta';
```

## 10. Cancelamento que não chegou ao Bling

**Sinal:** na loja, o pedido mostra "o hub não confirmou o cancelamento".

**O que fazer:** clique em **Avisar o hub de novo**. O estoque não volta duas vezes, e o hub ignora
aviso repetido. Se o pedido já estava no Bling, uma tarefa da fila muda a situação para Cancelado.
Se ela morrer, confira se `ERP_SITUACAO_CANCELADO` é o id certo na sua conta (ADR 0010).
