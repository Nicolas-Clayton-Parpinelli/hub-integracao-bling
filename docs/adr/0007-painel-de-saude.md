# ADR 0007: Painel de saúde feito no servidor, com métricas no Postgres

- **Status:** aceita
- **Data:** 10/12/2026
- **Etapa:** 8

## Contexto

O plano pede um painel com erros por endpoint, tamanho da fila, latência, token prestes a expirar
e a linha do tempo de cada pedido. Também pede os três momentos da demonstração (caos,
idempotência, reconciliação), feito em HTML no servidor, sem React e com custo zero.

## Decisão

1. **HTML no servidor (Jinja2), sem JavaScript de terceiros.** Gráfico em CSS. Nenhuma
   dependência nova: login e CSRF usam só `hmac` e `secrets`.
2. **O painel lê só o Postgres.** Ele precisa abrir justamente quando o Bling ou a loja estão
   fora do ar. As únicas chamadas para fora vêm dos botões, como o de caos.
3. **Login com o `ADMIN_TOKEN`.**
   - A sessão dura 12 h, num cookie assinado com HMAC que é HttpOnly, SameSite=Strict e
     `path=/painel` (desde a etapa 10, `path=/`: o login do Bling também confere a sessão, ADR 0009). Com `PAINEL_COOKIE_SEGURO=true`, o cookie só trafega por HTTPS.
   - A chave do cookie deriva do token, então trocar o token derruba as sessões.
   - Todo POST leva um token CSRF derivado do cookie. O Jinja escapa tudo, e o painel nunca usa
     `|safe`.
4. **Métricas em baldes por minuto, no Postgres.**
   - Cada processo (api e worker) soma em memória e grava a cada 10 s com um upsert que soma
     ao que já está no balde.
   - Há três origens:
     - `api`: o que chega ao hub, rotulado pelo modelo da rota (`/pedidos/{pedido_id}`);
     - o ERP: o que o hub chama no `bling` ou no `bling-falso`, com ids viram `{id}`;
     - `loja`: o que o hub chama na loja.
   - O painel e o `/health` ficam fora das métricas, porque a atualização automática da tela
     dominaria os números.
   - O cronômetro mede só a chamada HTTP. A espera do limitador de taxa é do hub e não entra como
     lentidão do Bling. Um 401 seguido de renovação do token conta como duas chamadas.
   - **429 tem coluna própria**, separada de 5xx e de "sem resposta" (status 0). No teste de caos,
     limite é esperado, e falha é outra coisa.
   - A latência fica em faixas (até 50, 100, 250, 500 ms, 1, 2,5, 5 s e acima), e o p95 é a faixa
     onde cai o 95º percentil.
   - Os registros ficam 7 dias. O worker apaga os antigos a cada minuto.
5. **Níveis que não gritam à toa.**
   - Na fila, "esperando nova tentativa" (backoff, caos) é normal. Problema é tarefa vencida há
     mais de 2 minutos sem ninguém pegar, o que indica worker parado.
   - Em endpoint, problema exige 3 ou mais falhas (5xx ou sem resposta) e mais de 5% na última
     hora: 1 falha em 2 chamadas (a loja reiniciando) é só atenção. 429 sozinho
     é só atenção.
   - O risco do login do Bling não é o access token, que se renova sozinho a cada ~6 h. É o
     refresh token: ele vale 30 dias, segundo a documentação do Bling, e só se renova quando o hub
     usa o Bling. O painel conta a idade desde a última renovação: atenção aos 20 dias, problema
     aos 27.
6. **`GET /saude` público,** com níveis e contagens, sem nome de cliente nem token. Responde 503
   quando há problema, para um monitor externo perceber. O health check do Render continua sendo o
   `/health`, que só testa o banco.
7. **Pendência do ADR 0004 resolvida:** os avisos `agrupado` que ficaram sem tarefa são varridos a
   cada minuto.

## Consequências

- **Ruim:** se um processo cair, perde até 10 s de métricas, que ainda estavam na memória. No
  desligamento normal (SIGTERM), a última janela é gravada.
- **Ruim:** o p95 é aproximado, porque mostra a faixa e não o valor exato. Para achar gargalo
  serve, para fechar SLA não.
- **Ruim:** "quem aprovou" continua sendo um nome digitado. Há um token só, sem usuários.
- **Ruim (resolvido):** o login não tinha limite de tentativas. Desde a etapa 10 são 10 por minuto
  por IP (ADR 0009), e o deploy recusa subir com token de admin curto.
- **Ruim:** cada requisição grava em memória e a cada 10 s no banco. É pouco, mas não é zero, e
  rotas inesperadas têm um teto de 5 000 chaves no buffer.
- **Ruim:** a atualização automática do painel recarrega a página inteira a cada 15 s, como uma
  `<meta refresh>`, sem JavaScript.
- **Pendência para a etapa 9:** os JSONs públicos `GET /pedidos` e `GET /pedidos/{id}` mostram dados do cliente. Eles
  vêm das etapas anteriores e precisam ser fechados com o token antes de o hub ir para a internet.
- **Bom:** o painel abre com o Bling fora do ar, mostra a diferença entre limite e falha, e as três
  demonstrações do plano (caos, 50 avisos → 1, reconciliação com aprovação) estão na tela.
