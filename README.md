# Hub de integração Bling

[![CI](https://github.com/Nicolas-Clayton-Parpinelli/hub-integracao-bling/actions/workflows/ci.yml/badge.svg)](https://github.com/Nicolas-Clayton-Parpinelli/hub-integracao-bling/actions/workflows/ci.yml)

Serviço em Python que sincroniza **pedidos, estoque e preço** entre uma loja virtual e o ERP Bling
(API v3). O foco é o que costuma dar errado em integração: o hub **não perde pedido, não duplica pedido
e se recupera sozinho** quando a API do Bling cai ou limita as chamadas.

**Demonstração:** https://hub-integracao-bling.onrender.com. Entre como visitante, sem senha, e siga o
roteiro de 5 minutos da página inicial. O serviço dorme depois de 15 minutos sem visita, e a primeira
visita espera cerca de 1 minuto.

> **Status:** as 10 etapas do plano estão concluídas. O projeto é de portfólio: na demonstração, ele
> roda contra um simulador da API do Bling (veja [Limitações](#limitações)).

| Recuperação sozinha: 429 e 500 até o envio (rodada local, esperas curtas) | Painel de saúde (visão do admin) |
|---|---|
| ![Linha do tempo de um pedido](docs/prints/05-painel-linha-do-tempo.png) | ![Visão geral do painel](docs/prints/04-painel-visao-geral.png) |

| Loja de exemplo | Reconciliação com aprovação |
|---|---|
| ![Loja](docs/prints/02-loja.png) | ![Reconciliação](docs/prints/06-painel-reconciliacao.png) |

## O que ele resolve

| Problema real de integração | Como o hub trata | Onde está a decisão |
|---|---|---|
| A API cai (500) ou limita (429) no meio do pedido | Fila no PostgreSQL com novas tentativas, espera crescente e fila de mortos | [ADR 0002](docs/adr/0002-fila-no-postgres.md), [0003](docs/adr/0003-novas-tentativas-e-duplicidade.md) |
| A resposta se perde e o pedido seria criado duas vezes | Antes de criar, procura no Bling pelo número da loja | [ADR 0003](docs/adr/0003-novas-tentativas-e-duplicidade.md) |
| O Bling manda o mesmo aviso várias vezes, fora de ordem | Grava cada aviso uma vez e relê o estado atual na API | [ADR 0004](docs/adr/0004-webhooks-do-erp.md) |
| Copiar o saldo do Bling desfaria as vendas em aberto | Loja = saldo no Bling − pedidos que o Bling ainda não baixou | [ADR 0005](docs/adr/0005-estoque-da-loja.md) |
| Alguém mexe no estoque por fora | Reconciliação diária: corrige para baixo sozinha, para cima só com aprovação | [ADR 0006](docs/adr/0006-reconciliacao-diaria.md) |
| Ninguém sabe se a integração está saudável | Painel com fila, avisos, login do Bling, chamadas por minuto e p95 | [ADR 0007](docs/adr/0007-painel-de-saude.md) |
| Pedido cancelado continua reservando e aberto no ERP | Cancelamento de ponta a ponta, inclusive durante o envio | [ADR 0010](docs/adr/0010-cancelamento-e-cliente-existente.md) |

## Stack

Python 3.12 · FastAPI · PostgreSQL 16 · SQLAlchemy 2 + Alembic · Jinja2 · pytest · Docker Compose ·
GitHub Actions · Render + Supabase

## Como as peças conversam

```
Loja (8002) ──pedido/cancelamento assinado (HMAC)──▶ Hub (8000) ──pedido + tarefa, mesma transação──▶ PostgreSQL
     ▲                                                 │  ▲                                              │
     └──────── estoque e preço (assinado) ─────────────┘  └── avisos do Bling (assinados)                │
                                                                                                         │
                                         Worker ◀── reivindica com FOR UPDATE SKIP LOCKED + lease ───────┘
                                           │
                                           └── OAuth2 + API v3 ──▶ Bling real ou Bling falso (8001)
```

1. **Compra.** A loja baixa o próprio estoque com os produtos travados e manda o pedido ao hub,
   assinado com HMAC-SHA256 e com horário (assinatura errada ou com mais de 5 minutos é recusada).
2. **Registro.** O hub grava o pedido **e** a tarefa na mesma transação e responde 202 na hora. Um
   `id_externo` entra uma vez só.
3. **Envio.** O worker pega a tarefa com `FOR UPDATE SKIP LOCKED` e um *lease*; um contador de
   execução (*fencing*) impede que um worker atrasado grave por cima. Antes de criar, procura o
   pedido no Bling. O contato do cliente é reaproveitado pelo CPF.
4. **Falhas.** 5xx e timeout tentam de novo com espera crescente e sorteada; 429 espera no mínimo 15 s;
   dado recusado ou SKU inexistente vai para a fila de mortos; sem login, pausa sem gastar tentativa.
5. **Volta.** Os avisos do Bling disparam a releitura do pedido, do estoque ou do preço, e a loja
   recebe o disponível calculado.

Cada passo e cada falha ficam na **linha do tempo** do pedido.

## Limitações

O que o projeto **não** faz, ou só fez no simulador:

- **Bling real:** o login OAuth2, as leituras e o formato das respostas foram conferidos numa conta de
  teste do Bling. As respostas reais, anonimizadas, viraram testes de contrato. A demonstração no ar
  usa o simulador, porque a conta de teste vence. **Não foram conferidos no Bling real:** o id da
  situação "Cancelado" e a busca de contato por CPF (ADR 0010).
- **Fora do escopo:** frete, desconto por pedido, mais de um depósito, variações de produto e
  devolução parcial. O pedido vai ao Bling com os itens e o preço unitário.
- **Um worker só.** Isso basta para o limite de 3 req/s do Bling, mas a vazão não cresce com mais
  máquinas sem mudar a fila (ADR 0002).
- **Demonstração grátis:** o serviço dorme sem visita e recomeça do zero ao acordar, porque o
  simulador vive na memória. A reconciliação "diária" só roda se o serviço estiver acordado.
- **Limite de requisições na memória:** a proteção por IP do serviço publicado vale por processo
  (ADR 0009). Com mais de uma instância, precisaria ir para o banco ou para um Redis.

## Como rodar

Com Docker (recomendado), sobe hub, worker, loja, Bling falso e PostgreSQL:

```bash
cp .env.example .env    # preencha as 4 variáveis obrigatórias do topo
docker compose up --build
```

| Endereço | O que é |
|---|---|
| http://localhost:8000/painel | Painel (entre com o `ADMIN_TOKEN`) |
| http://localhost:8000/bling/login | Conecta ao Bling falso: clique em **Autorizar** |
| http://localhost:8002 | Loja de exemplo |
| http://localhost:8001 | Bling falso |
| http://localhost:8000/docs | API do hub (OpenAPI) |

Sem Docker, com um PostgreSQL rodando, o jeito mais simples é o **serviço único** (o mesmo do
deploy): hub, worker, loja e Bling falso num processo só, em http://localhost:8000.

```bash
python -m venv .venv
source .venv/bin/activate          # no Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env               # e, no .env, as URLs do serviço único:
#   LOJA_API_URL=http://127.0.0.1:8000/loja
#   HUB_WEBHOOK_URL=http://127.0.0.1:8000/webhooks/loja/pedidos
#   MOCK_BLING_URL_INTERNA=http://127.0.0.1:8000/bling-falso
#   MOCK_BLING_URL_PUBLICA=http://localhost:8000/bling-falso
#   MOCK_BLING_WEBHOOK_URL=http://127.0.0.1:8000/webhooks/bling-falso
alembic upgrade head
python -m app.tudo_em_um
```

`uvicorn app.main:app` sobe só o hub, sem worker, loja nem simulador: as compras não viram pedido.

Todas as variáveis estão explicadas no [`.env.example`](.env.example).

## Testes

```bash
pytest -v
ruff check . && ruff format --check .
```

O CI ([GitHub Actions](.github/workflows/ci.yml)) roda em todo PR:

- **auditoria das dependências** (`pip-audit`): o CI falha se alguma tiver vulnerabilidade conhecida;
- **lint, migrações e mais de 320 testes** (contando cada caso dos testes parametrizados) contra um PostgreSQL de verdade, com cobertura mínima de
  90%. Os testes cobrem corridas entre workers, lease vencido, fencing, aviso duplicado, cancelamento
  durante o envio e a fila travando por índice único;
- **ponta a ponta no Docker** ([`scripts/e2e_compose.sh`](scripts/e2e_compose.sh)): login OAuth2,
  compra, pedido criado pelo worker, modo caos com 500 e 429 e a fila se recuperando, o mesmo aviso
  50 vezes (1 guardado, 49 descartados), estoque certo na loja, reconciliação com aprovação, painel e
  cancelamento;
- **testes de contrato** ([`tests/test_contrato_mock.py`](tests/test_contrato_mock.py)): o adaptador
  do Bling real roda contra o simulador, e o simulador precisa devolver todos os campos das respostas
  gravadas da API real.

As proteções importantes passaram por **teste de mutação manual**: a guarda foi desfeita de
propósito para conferir que algum teste falha. O resultado está nas descrições dos PRs da etapa 10.

## Bling falso

Um simulador da API v3, que sobe junto com o `docker compose`. Ele imita:

- OAuth2 com tela de autorizar, `code` de uso único e refresh token trocado a cada uso;
- produtos, saldos, depósitos, contatos e pedidos de venda, com erros no formato do Bling;
- pedido em aberto que **não** baixa estoque: só baixa quando a situação muda para Atendido;
- o limite de **3 requisições por segundo** por token;
- avisos (webhooks) assinados, repetidos e fora de ordem, e o webhook desativado depois de muitas falhas.

**Modo caos**, pelo painel ou pela API:

```bash
curl -X POST localhost:8001/_caos -H "Content-Type: application/json" \
     -d '{"taxa_429": 0.3, "taxa_500": 0.1, "latencia_ms": 2000}'
curl -X POST localhost:8001/_caos -H "Content-Type: application/json" -d '{"proximas": [500, 429]}'
curl -X DELETE localhost:8001/_caos
```

No serviço publicado, essas rotas pedem `X-Admin-Token` (`MOCK_BLING_ADMIN_TOKEN`).

## Endpoints do hub

Quem chama cada rota: **público** (qualquer um), **assinado** (HMAC da loja ou do Bling) ou **admin**
(cabeçalho `X-Admin-Token`).

| Método | Rota | Acesso | O que faz |
|---|---|---|---|
| GET | `/health` | público | 200 se o banco responde, 503 se não |
| GET | `/saude` | público | Níveis e contagens, sem dado de cliente; 503 com "problema" |
| GET | `/bling/login` | painel (admin) | Começa o login OAuth2 no Bling |
| GET | `/bling/callback` | público | Confere o `state` e o cookie de quem começou, e guarda os tokens |
| GET | `/bling/status` | admin | Se está conectado e quando vence (nunca mostra o token) |
| POST | `/webhooks/loja/pedidos` | assinado | Pedido novo da loja |
| POST | `/webhooks/loja/pedidos/cancelamentos` | assinado | Cancelamento da loja (assinatura própria) |
| POST | `/webhooks/{bling, bling-falso}` | assinado | Avisos do ERP (`X-Bling-Signature-256`) |
| GET | `/pedidos` e `/pedidos/{id}` | admin | Pedidos; o detalhe traz itens e linha do tempo |
| GET | `/fila` e `/fila/mortas` | admin | Tarefas por situação e fila de mortos |
| POST | `/fila/tarefas/{id}/reprocessar` | admin | Devolve uma tarefa morta à fila |
| GET | `/webhooks/resumo` e `/webhooks/eventos` | admin | Avisos recebidos, únicos e descartados |
| GET | `/estoque` | admin | Por SKU: saldo no ERP, reservas e o que foi à loja |
| POST | `/estoque/ressincronizar` | admin | Recalcula todos os SKUs |
| POST | `/reconciliacao` | admin | Roda agora (`{"nome"}`) |
| GET | `/reconciliacao`, `/reconciliacao/{id}` e `/reconciliacao/pendentes` | admin | Rodadas, relatório e pendências |
| POST | `/reconciliacao/divergencias/{id}/aprovar` e `.../rejeitar` | admin | Decide com o nome de quem decidiu |

O painel (`/painel`) usa login com cookie assinado e CSRF em todo formulário. O visitante vê tudo com
os nomes de clientes mascarados.

## Documentação

- [Decisões (ADRs)](docs/adr): o porquê de cada escolha, com as alternativas descartadas.
- [Runbook](docs/runbook.md): o que fazer quando cada alerta do painel acende.
- Deploy: [ADR 0008](docs/adr/0008-deploy-servico-unico.md) e [`render.yaml`](render.yaml).
  Para publicar a sua cópia:
  1. Crie um projeto no Supabase.
  2. Crie o serviço no Render pelo Blueprint.
  3. Cole a `DATABASE_URL` do *Session pooler*. Os outros segredos o Render gera sozinho.

## Como foi feito

**Eu não escrevi o código.** O código foi escrito pelo **Claude (IA da Anthropic)**. A estruturação
do projeto e a aprovação de tudo o que entrou foram minhas, Nicolas Parpinelli.

O que foi meu:

- **Estrutura do projeto:** escolhi o problema, escrevi o plano com as 10 etapas e defini as regras
  (custo zero, Docker, uma branch e um PR por etapa) e o que contava como pronto em cada etapa.
- **Aprovação:** nada entrou sem passar por mim. Li e reli cada entrega, aceitei o que era bom para
  o sistema, recusei o que era ruim e aprovei cada PR antes do merge.
- **Decisões de escopo:** decidi o que entrava e o que ficava como limitação. Por exemplo,
  cancelamento e cliente existente entraram; frete e desconto ficaram de fora; o visitante só
  lê no painel.
- **Avaliação:** o projeto passou por duas bancas de 12 avaliações independentes, também feitas
  com IA. Das críticas, entraram as que eu concordei depois de ler; as que eu não concordei
  ficaram de fora.
- **Bling real e deploy:** criei o aplicativo na conta de teste do Bling, fiz o login OAuth2 de
  verdade, configurei as transições de estoque, rodei o projeto no Docker na minha máquina e montei
  o deploy (Supabase e Render).

As decisões e o porquê de cada uma estão nos ADRs, e cada correção chegou com um teste que falha
sem ela.

## Licença

[MIT](LICENSE)
