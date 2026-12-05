# Hub de integração Bling

Serviço em Python que sincroniza pedidos, estoque e preços entre uma loja virtual e o ERP Bling (API v3).
O foco é confiabilidade: não perder pedido, não duplicar pedido e se recuperar sozinho quando a API cai.

> **Status:** etapa 3 de 10 concluída — loja mínima gera pedidos que o hub cria no Bling (real ou falso).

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
Loja (8002) ──webhook assinado (HMAC)──▶ Hub (8000) ──OAuth2 + API v3──▶ Bling real ou Bling falso (8001)
                                           │
                                           └── PostgreSQL: pedidos, linha do tempo, tokens criptografados
```

1. O cliente compra na **loja**. A loja baixa o próprio estoque numa transação com os produtos
   travados (`FOR UPDATE`), então duas compras do último item não vendem o mesmo item duas vezes.
2. A loja manda o pedido ao **hub** num webhook assinado com HMAC-SHA256 (`X-Loja-Assinatura`) e com
   horário (`X-Loja-Timestamp`). O hub recusa assinatura errada e requisição com mais de 5 minutos.
3. O hub grava o pedido (um `id_externo` só entra uma vez: restrição `UNIQUE`), encontra o produto no
   ERP pelo SKU, cria ou reaproveita o contato do cliente e cria o pedido de venda. Cada passo fica na
   **linha do tempo** do pedido (`GET /pedidos/{id}`).
4. Se o ERP falhar, o pedido fica como `erro`, marcado como **temporário** (429, 5xx: vale tentar de novo)
   ou **permanente** (SKU inexistente, dado inválido: precisa de alguém). As novas tentativas automáticas
   entram na etapa 4, com a fila de tarefas.

> Nesta etapa o hub chama o ERP dentro do próprio webhook. Isso deixa a resposta à loja lenta quando o
> ERP está lento, e é exatamente o que a fila da etapa 4 resolve.

## Bling falso

Sobe junto com `docker compose up` em `http://localhost:8001` e imita a API v3:

- OAuth2 com tela de autorizar, `code` de uso único que vence em 30 s e refresh token trocado a cada uso;
- produtos, saldos e lançamentos de estoque (`B`, `E`, `S`), depósitos, contatos e pedidos de venda
  (o pedido baixa o estoque);
- erros no mesmo formato do Bling (`{"error": {"type", "message", "description", "fields"}}`);
- limite real de **3 requisições por segundo** por token (acima disso, 429).

Com `ERP_BACKEND=mock` (o padrão), o hub usa **o mesmo adaptador** do Bling real; só os endereços
mudam. Para conectar: abra `http://localhost:8000/bling/login` e clique em **Autorizar**.

### Modo caos

```bash
# 30% das respostas com 429, 10% com 500 e 2 s de lentidão
curl -X POST localhost:8001/_caos -H "Content-Type: application/json" \
     -d '{"taxa_429": 0.3, "taxa_500": 0.1, "latencia_ms": 2000}'

# Ou uma sequência exata: a próxima dá 500, a seguinte 429, depois volta ao normal
curl -X POST localhost:8001/_caos -H "Content-Type: application/json" -d '{"proximas": [500, 429]}'

curl -X DELETE localhost:8001/_caos   # desliga
curl -X POST localhost:8001/_reset    # volta aos dados iniciais
```

## Conectar ao Bling real

1. Crie um aplicativo **privado** no Bling (Central de Extensões → Área do integrador) com o link de
   redirecionamento `http://localhost:8000/bling/callback`.
2. No `.env`, preencha `BLING_CLIENT_ID`, `BLING_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEY`,
   `LOJA_WEBHOOK_SECRET` e `ERP_BACKEND=real`.
3. Suba a aplicação e abra `http://localhost:8000/bling/login`. Depois de autorizar, `/bling/status`
   mostra a conexão.

**Segurança dos tokens:** ficam no PostgreSQL criptografados (Fernet); o `state` do OAuth2 é de uso
único e vence em 10 minutos (proteção contra CSRF); a renovação trava a linha do token
(`SELECT … FOR UPDATE`) para dois processos não gastarem o mesmo refresh token, já que o Bling
bloqueia o IP após 20 pedidos de token em 1 minuto.

### Gravar respostas reais (anonimizadas)

```bash
docker compose run --rm -v ./tests/fixtures/bling:/app/tests/fixtures/bling api python -m scripts.gravar_respostas
```

Nomes, documentos, e-mails, telefones e endereços viram `<anonimizado>`. Revise antes de commitar.

## Testes

```bash
pytest -v
ruff check . && ruff format --check .
```

O CI roda lint, migrações e testes contra um PostgreSQL real. Depois sobe o `docker compose`
(hub + Bling falso + loja + Postgres) e roda o fluxo inteiro de ponta a ponta
(`scripts/e2e_compose.sh`): login OAuth2, compra na loja, pedido no hub e pedido no Bling falso.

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

A loja fica em `http://localhost:8002` e o Bling falso em `http://localhost:8001`.

## Roteiro

1. Esqueleto: Docker Compose, CI, primeiro teste ✔
2. Conexão com o Bling real (OAuth2) e Bling falso com modo caos ✔
3. Loja mínima e criação de pedido ✔
4. Fila de tarefas no PostgreSQL, novas tentativas e fila de mortos (DLQ)
5. Idempotência dos webhooks
6. Sincronização de estoque e preço
7. Reconciliação diária
8. Painel de saúde
9. Deploy (Render + Supabase)
