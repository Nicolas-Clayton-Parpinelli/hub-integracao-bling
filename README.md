# Hub de integração Bling

Serviço em Python que sincroniza pedidos, estoque e preços entre uma loja virtual e o ERP Bling (API v3).
O foco é confiabilidade: não perder pedido, não duplicar pedido e se recuperar sozinho quando a API cai.

> **Status:** etapa 1 de 10 — esqueleto (API, banco, Docker, CI). As funcionalidades entram nas próximas etapas.

## Por que um "Bling falso"?

O Bling é um ERP pago. Para o projeto funcionar sem custo e ser testável de ponta a ponta, ele roda contra um
**simulador da API v3** (mesmos formatos, OAuth2, webhooks e erros como 429 e 500). O código fala com uma interface
`ErpClient`, e trocar o simulador pelo Bling real é mudar a variável `ERP_BACKEND`. Integrações sérias usam
simuladores assim para testes; o motivo está registrado em `docs/adr/`.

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

## Testes

```bash
pytest -v
ruff check . && ruff format --check .
```

O CI roda lint, migrações e testes contra um PostgreSQL real, e também sobe o `docker compose` e consulta o
`/health`.

## Endpoints

| Método | Rota | O que faz |
|---|---|---|
| GET | `/health` | `200` se o banco responde; `503` se não responde |

## Roteiro

1. ~~Esqueleto: Docker Compose, CI, primeiro teste~~
2. Bling falso (produtos, pedidos, estoque, OAuth2, erros configuráveis)
3. Loja mínima e criação de pedido
4. Fila de tarefas no PostgreSQL, novas tentativas e fila de mortos (DLQ)
5. Idempotência dos webhooks
6. Sincronização de estoque e preço
7. Reconciliação diária
8. Painel de saúde
9. Deploy (Render + Supabase)
