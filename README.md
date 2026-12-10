# Hub de integração Bling

Serviço em Python que sincroniza pedidos, estoque e preços entre uma loja virtual e o ERP Bling (API v3).
O foco é confiabilidade: não perder pedido, não duplicar pedido e se recuperar sozinho quando a API cai.

> **Status:** etapa 6 de 10 concluída — estoque e preço do Bling chegam à loja sem desfazer as vendas.

## Por que um "Bling falso"?

O Bling é um ERP pago. Para o projeto funcionar sem custo e ser testável de ponta a ponta, ele roda contra um
**simulador da API v3** (mesmos formatos, OAuth2, webhooks e erros como 429 e 500). O código fala com uma interface
`ErpClient`, e trocar o simulador pelo Bling real é mudar a variável `ERP_BACKEND`. Integrações sérias usam
simuladores assim para testes; o motivo está em [`docs/adr/0001`](docs/adr/0001-bling-falso-e-adaptador.md).

## Stack

Python 3.12 · FastAPI · PostgreSQL 16 · SQLAlchemy 2 + Alembic · pytest · Docker Compose · GitHub Actions

## Como rodar

Com Docker (recomendado):

```bash
docker compose up --build
curl http://localhost:8000/health
```

Sem Docker (precisa de um PostgreSQL rodando):

```bash
python -m venv .venv
source .venv/bin/activate          # no Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env               # ajuste DATABASE_URL se precisar
alembic upgrade head
uvicorn app.main:app --reload
```

## Como as peças conversam

```
Loja (8002) ──webhook assinado──▶ Hub (8000) ──grava pedido + tarefa──▶ PostgreSQL
                                                                          │
                                   Worker ◀──reivindica (SKIP LOCKED)─────┘
                                     │
                                     └──OAuth2 + API v3──▶ Bling real ou Bling falso (8001)
```

1. O cliente compra na **loja**. A loja baixa o próprio estoque numa transação com os produtos
   travados (`FOR UPDATE`), então duas compras do último item não vendem o mesmo item duas vezes.
2. A loja manda o pedido ao **hub** num webhook assinado com HMAC-SHA256 (`X-Loja-Assinatura`) e com
   horário (`X-Loja-Timestamp`). O hub recusa assinatura errada e requisição com mais de 5 minutos.
3. O hub grava o pedido **e uma tarefa na fila, na mesma transação**, e responde na hora (202). Um
   `id_externo` só entra uma vez, e nunca há duas tarefas ativas para o mesmo pedido.
4. O **worker** pega a tarefa com `FOR UPDATE SKIP LOCKED` e um *lease*, procura no ERP se o pedido já
   existe (para não duplicar), encontra o produto pelo SKU, cria ou reaproveita o contato e cria o
   pedido de venda. Cada passo e cada falha ficam na **linha do tempo** (`GET /pedidos/{id}`).
5. Se o ERP falhar, a fila decide ([ADR 0003](docs/adr/0003-novas-tentativas-e-duplicidade.md)):
   - 5xx e timeout: tenta de novo com espera crescente e variação aleatória;
   - 429: o mesmo, com espera mínima maior;
   - dado recusado ou SKU inexistente: **fila de mortos**, com reprocessamento manual;
   - sem token válido: pausa sem gastar tentativa até um novo login.

Por que a fila está no PostgreSQL, e não no Redis: [ADR 0002](docs/adr/0002-fila-no-postgres.md).

### Avisos do Bling (webhooks)

O Bling avisa quando um pedido ou um estoque muda. Ele pode mandar o **mesmo aviso várias vezes** e
**fora de ordem**, e desativa o webhook se o hub não responder 2xx em 5 segundos
([ADR 0004](docs/adr/0004-webhooks-do-erp.md)). Por isso o hub:

1. confere a assinatura `X-Bling-Signature-256` sobre os bytes recebidos;
2. grava o aviso **uma vez só** (`companyId` + `eventId` únicos); as repetições só somam um contador;
3. enfileira uma **releitura** do recurso na API (uma por recurso esperando) e responde na hora;
4. o worker relê o estado atual, de modo que a ordem dos avisos não importa.

`GET /webhooks/resumo` mostra quantos avisos chegaram, quantos eram únicos e quantos foram
descartados por duplicidade. Com o Bling falso repetindo cada aviso 50 vezes, o CI confere
"1 único, 49 descartados".

### Estoque e preço (Bling → loja)

O Bling **não baixa o estoque** de um pedido em aberto: a baixa vem quando o pedido vira Atendido.
Copiar o saldo do Bling para a loja desfaria as vendas. Por isso ([ADR 0005](docs/adr/0005-estoque-da-loja.md)):

```
disponível na loja = saldo no Bling − pedidos da loja que o Bling ainda não descontou
```

- Recalculado do zero a cada aviso de estoque ou de pedido, a cada compra e na ressincronização.
- Em caso de dúvida (situação desconhecida, Bling fora do ar), mostra estoque **de menos**, nunca de mais.
- O preço muda na loja quando o Bling avisa que o produto mudou.
- `GET /estoque` mostra, por SKU, o saldo no Bling, as reservas e o que foi para a loja.

### Reconciliação diária

Uma vez por dia (a partir das 3h de Brasília, ou quando você pedir), o hub compara a loja com o
Bling, SKU por SKU ([ADR 0006](docs/adr/0006-reconciliacao-diaria.md)):

| Encontrou | O que acontece |
|---|---|
| Loja com **mais** estoque do que devia | Corrige na hora, para baixo |
| Loja com **menos** estoque do que devia | Fica pendente até alguém aprovar |
| Preço diferente | Fica pendente até alguém aprovar |
| SKU só na loja ou só no Bling | Só informa |

Enquanto houver pendência, os recálculos de rotina podem **baixar** a loja, mas não subir.
Assim uma compra no meio do caminho não aplica sem aprovação o aumento que estava esperando.
Cada decisão guarda quem aprovou e quando.

```bash
curl -X POST localhost:8000/reconciliacao -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Content-Type: application/json" -d '{"nome": "Nicolas"}'
curl localhost:8000/reconciliacao/pendentes
curl -X POST localhost:8000/reconciliacao/divergencias/1/aprovar -H "X-Admin-Token: $ADMIN_TOKEN" \
  -H "Content-Type: application/json" -d '{"nome": "Nicolas"}'
```

### Painel de saúde

Abra `http://localhost:8000/painel` e entre com o `ADMIN_TOKEN` do `.env` ([ADR 0007](docs/adr/0007-painel-de-saude.md)).

- **Visão geral:** conexão com o Bling (quantos dias faltam para o login vencer), fila (prontas,
  atrasadas, esperando nova tentativa, mortas), avisos recebidos e descartados, reconciliação,
  gráfico das chamadas ao Bling por minuto (ok, 429 e falha) e a tabela de endpoints da última
  hora, com erros, média e p95.
- **Pedidos:** a linha do tempo de cada um.
- **Fila:** a fila de mortos, com o botão **Reprocessar**.
- **Reconciliação:** aprovar ou rejeitar com o seu nome, e rodar na hora.
- **Teste de caos** (só com o Bling falso): botões que ligam 429, 500 ou lentidão.

O painel lê só o banco: abre mesmo com o Bling fora do ar. `GET /saude` dá o mesmo resumo em
JSON, sem dados de cliente, e responde 503 quando algo está em "problema".

## Bling falso

Sobe junto com `docker compose up` em `http://localhost:8001` e imita a API v3:

- OAuth2 com tela de autorizar, `code` de uso único que vence em 30 s e refresh token trocado a cada uso;
- como a conta real, pedido em aberto **não** baixa estoque; mudar a situação para Atendido
  (`PATCH /Api/v3/pedidos/vendas/{id}/situacoes/9`) lança o estoque e Cancelado (12) devolve;
- produtos, saldos e lançamentos de estoque (`B`, `E`, `S`), depósitos, contatos e pedidos de venda
  (o pedido baixa o estoque);
- erros no mesmo formato do Bling (`{"error": {"type", "message", "description", "fields"}}`);
- limite real de **3 requisições por segundo** por token (acima disso, 429).

Com `ERP_BACKEND=mock` (o padrão), o hub usa **o mesmo adaptador** do Bling real; só os endereços
mudam. Para conectar: abra `http://localhost:8000/bling/login` e clique em **Autorizar**.

### Modo caos

> Os endereços `/_caos`, `/_estoque_sem_aviso` e `/_reset` não têm senha: existem só no simulador, para testes e demonstração.

```bash
# 30% das respostas com 429, 10% com 500 e 2 s de lentidão
curl -X POST localhost:8001/_caos -H "Content-Type: application/json" \
     -d '{"taxa_429": 0.3, "taxa_500": 0.1, "latencia_ms": 2000}'

# Ou uma sequência exata: a próxima dá 500, a seguinte 429, depois volta ao normal
curl -X POST localhost:8001/_caos -H "Content-Type: application/json" -d '{"proximas": [500, 429]}'

curl -X DELETE localhost:8001/_caos   # desliga
curl -X POST localhost:8001/_reset    # volta aos dados iniciais
```

## No ar (Render + Supabase)

Demonstração em um único serviço grátis do Render, com o banco no Supabase
([ADR 0008](docs/adr/0008-deploy-servico-unico.md)):

| Caminho | O que é |
|---|---|
| `/loja/` | Loja de exemplo: faça uma compra |
| `/painel` | Painel de saúde (login com o `ADMIN_TOKEN`) |
| `/bling-falso/` | Simulador da API v3 do Bling |
| `/docs` | API do hub (OpenAPI) |

Antes de entrar, saiba de três coisas:

- **Acordar:** depois de 15 minutos sem visita, o serviço dorme, e a primeira visita espera cerca
  de 1 minuto.
- **Dados:** a demonstração usa o Bling falso e **recomeça do zero sempre que o serviço acorda**,
  porque o simulador vive na memória.
- **Bling real:** ele foi conferido localmente (ADRs 0003 e 0005), mas não fica no ar porque o
  período de teste vence.

Para publicar a sua cópia:

1. No Supabase, crie um projeto na região **East US (N. Virginia)**, a mesma do Render. Copie a
   string **Session pooler** (Connect > Session pooler).
2. No Render, crie o serviço pelo `render.yaml` (Blueprint) ou manualmente com os mesmos valores.
   Os segredos são gerados pelo próprio Render.
3. Cole a `DATABASE_URL` no painel do Render (Environment) e faça o deploy. Se algum segredo estiver
   fraco, o serviço se recusa a subir e diz qual.
4. Pegue o `ADMIN_TOKEN` no Environment do Render para entrar no painel.

## Conectar ao Bling real

1. Crie um aplicativo **privado** no Bling (Central de Extensões → Área do integrador) com o link de
   redirecionamento `http://localhost:8000/bling/callback`.
2. No `.env`, preencha `BLING_CLIENT_ID`, `BLING_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEY`,
   `LOJA_WEBHOOK_SECRET`, `ADMIN_TOKEN` e `ERP_BACKEND=real`.
3. Suba a aplicação e abra `http://localhost:8000/bling/login`. Depois de autorizar, `/bling/status`
   mostra a conexão.

**Segurança dos tokens:** ficam no PostgreSQL criptografados (Fernet); o `state` do OAuth2 é de uso
único e vence em 10 minutos (proteção contra CSRF); a renovação trava a linha do token
(`SELECT … FOR UPDATE`) para dois processos não gastarem o mesmo refresh token, já que o Bling
bloqueia o IP após 20 pedidos de token em 1 minuto.

### Gravar respostas reais (anonimizadas)

```bash
docker compose run --rm -v ./gravacoes:/app/gravacoes api python -m scripts.gravar_respostas
```

Os arquivos vão para a pasta `gravacoes/`, que o Git ignora. Nomes, documentos, e-mails, telefones
e endereços viram `<anonimizado>`. Revise antes de copiar algum para `tests/fixtures/bling`.

## Testes

```bash
pytest -v
ruff check . && ruff format --check .
```

O CI roda lint, migrações e testes contra um PostgreSQL real. Depois sobe o `docker compose`
(hub + Bling falso + loja + Postgres) e roda o fluxo inteiro de ponta a ponta
(`scripts/e2e_compose.sh`): login OAuth2, compra na loja, pedido criado pelo worker no Bling falso
e, com o modo caos devolvendo 500 e 429, a fila tentando de novo até enviar. Depois o Bling falso
entrega cada aviso 50 vezes, e o hub guarda um e descarta 49. Por fim, confere que a loja mostra
o estoque certo (saldo do Bling menos os pedidos em aberto).

Os **testes de contrato** (`tests/test_contrato_mock.py`) rodam o adaptador do Bling real contra o
Bling falso e conferem se o falso devolve todos os campos das respostas gravadas da API real.

## Endpoints

| Método | Rota | O que faz |
|---|---|---|
| GET | `/health` | `200` se o banco responde; `503` se não responde |
| GET | `/bling/login` | Redireciona para a autorização do Bling |
| GET | `/bling/callback` | Recebe o code, valida o state e guarda os tokens |
| GET | `/bling/status` | Diz se está conectado e quando o token vence (nunca mostra o token) |
| POST | `/webhooks/loja/pedidos` | Recebe pedido da loja (exige assinatura HMAC) |
| GET | `/pedidos` | Últimos pedidos e o estado de cada um no ERP |
| GET | `/pedidos/{id}` | Pedido com itens e linha do tempo |
| GET | `/fila` | Quantidade de tarefas por situação |
| GET | `/fila/mortas` | Fila de mortos (exige `X-Admin-Token`) |
| POST | `/fila/tarefas/{id}/reprocessar` | Devolve uma tarefa morta à fila (exige `X-Admin-Token`) |
| POST | `/webhooks/bling` e `/webhooks/bling-falso` | Avisos do ERP (exige `X-Bling-Signature-256`) |
| GET | `/webhooks/resumo` | Recebidos, únicos e descartados por duplicidade |
| GET | `/webhooks/eventos` | Últimos avisos, com status e repetições |
| GET | `/estoque` | Por SKU: saldo no ERP, reservas e o disponível mandado à loja |
| POST | `/estoque/ressincronizar` | Recalcula todos os SKUs da loja (exige `X-Admin-Token`) |
| GET | `/painel` | Painel de saúde (login com o `ADMIN_TOKEN`) |
| GET | `/saude` | Resumo da saúde em JSON; 503 quando há problema |
| POST | `/reconciliacao` | Roda a reconciliação agora (exige `X-Admin-Token` e `{"nome"}`) |
| GET | `/reconciliacao` | Últimas rodadas, com a situação e a contagem por ação |
| GET | `/reconciliacao/{id}` | Relatório de uma rodada, com cada divergência |
| GET | `/reconciliacao/pendentes` | Divergências esperando decisão |
| POST | `/reconciliacao/divergencias/{id}/aprovar` | Aprova e recalcula na hora (exige `X-Admin-Token` e `{"nome"}`) |
| POST | `/reconciliacao/divergencias/{id}/rejeitar` | Deixa a loja como está (exige `X-Admin-Token` e `{"nome"}`) |

A loja fica em `http://localhost:8002` e o Bling falso em `http://localhost:8001`.

## Roteiro

1. Esqueleto: Docker Compose, CI, primeiro teste ✔
2. Conexão com o Bling real (OAuth2) e Bling falso com modo caos ✔
3. Loja mínima e criação de pedido ✔
4. Fila de tarefas no PostgreSQL, novas tentativas e fila de mortos (DLQ) ✔
5. Idempotência dos webhooks ✔
6. Sincronização de estoque e preço ✔
7. Reconciliação diária ✔
8. Painel de saúde ✔
9. Deploy (Render + Supabase) ✔ — https://hub-integracao-bling.onrender.com
