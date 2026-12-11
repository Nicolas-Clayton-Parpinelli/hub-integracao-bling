# ADR 0002: Fila de tarefas no próprio PostgreSQL

- **Status:** aceita
- **Data:** 05/12/2026
- **Etapa:** 4

## Contexto

Enviar o pedido ao ERP dentro do webhook (etapa 3) fazia a loja esperar o Bling e perdia o
pedido se o Bling estivesse fora do ar. Precisamos de uma fila com novas tentativas.
Restrição do projeto: custo zero e o menor número de serviços possível.

## Decisão

Tabela `tarefas` no PostgreSQL que o hub já usa, com:

1. **Outbox:** o pedido e a tarefa são gravados na mesma transação. Ou existem os dois, ou nenhum.
   Um índice único parcial (`tipo, pedido_id` onde `status` é `pendente` ou `executando`) impede
   duas tarefas ativas para o mesmo pedido, mesmo com o webhook repetido.
2. **Reivindicação com lease, em transação curta:**
   `UPDATE … WHERE id = (SELECT … FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING …`, depois commit.
   `SKIP LOCKED` faz dois workers nunca pegarem a mesma tarefa.
3. **O resultado é gravado em outra transação.** Não seguramos uma transação aberta durante a
   chamada ao ERP porque a renovação do token faz commit no meio do caminho: a trava sumiria e outro
   worker pegaria a tarefa. O cliente do ERP usa uma sessão própria, separada da do pedido.
4. **Reaper:** um worker que morre deixa a tarefa `executando` com `lease_ate` no passado; o próximo
   ciclo devolve a tarefa para `pendente`.
5. **Fencing:** a reivindicação incrementa `execucao`, um contador que **só sobe** e serve de token.
   Só quem tem a execução atual grava o resultado; um worker "ressuscitado" depois do lease é ignorado.
   Não usamos `tentativas` para isso porque ela volta (pausa por falta de login e reprocessamento da
   fila de mortos); há um teste com exatamente essa sequência.
6. **Um worker por instalação.** O limite de 3 req/s do Bling é por conta e o limitador do cliente é
   por processo. Mais workers exigiriam dividir a taxa entre eles.

## Deploy (etapa 9)

> Texto corrigido na etapa 10: a primeira versão dizia que a thread seria ligada por uma variável de ambiente, o que não foi feito.

O plano gratuito do Render não oferece *background worker*: só serviço web, PostgreSQL e Key Value
são gratuitos, e o worker começa no plano pago. Para manter o custo zero, no deploy o laço do worker
roda **como uma thread dentro do próprio serviço web** (`app/tudo_em_um.py`, ADR 0008), sempre que
o serviço único sobe; no `docker-compose.yml` ele continua sendo um processo separado.
Continua sendo um único worker, então as garantias acima e o limite de 3 req/s não mudam.
Contra: o serviço web gratuito dorme depois de 15 minutos sem acesso, e a fila só anda quando ele
acorda. Num deploy pago, o worker volta a ser um processo separado, como no `docker-compose.yml`.

## Alternativas descartadas

- **Redis/RabbitMQ:** mais um serviço para subir, monitorar e pagar no deploy. O volume do projeto
  (dezenas de pedidos por minuto) cabe com folga no PostgreSQL.
- **Celery:** precisa de um broker (o mesmo problema acima) e esconderia justamente o que este projeto
  quer mostrar: lease, fencing e backoff feitos à mão e testados.

## Consequências

- **Bom:** um serviço a menos; a tarefa e o pedido ficam consistentes (mesma transação); dá para
  inspecionar a fila com SQL.
- **Ruim:** a consulta de reivindicação roda a cada segundo quando a fila está ociosa (custo
  desprezível neste volume; `LISTEN/NOTIFY` resolveria se crescer).
- **Ruim:** a vazão total fica limitada por um worker, o que é aceitável porque o gargalo real é o
  limite de requisições do próprio Bling.
