# ADR 0004: Avisos (webhooks) do Bling: idempotência e ordem

- **Status:** aceita
- **Data:** 05/12/2026

## Contexto

Pela documentação do Bling (`developer.bling.com.br/webhooks`):

- o aviso tem `eventId`, `date`, `version`, `event` (ex.: `stock.updated`), `companyId` e `data`;
- a assinatura vem em `X-Bling-Signature-256`: `sha256=` + HMAC (hex) do corpo, com o client
  secret do aplicativo como chave;
- só conta como entregue um **2xx em até 5 segundos**; senão o Bling tenta de novo por até 3 dias e,
  se continuar falhando, **desativa** o webhook daquele recurso até alguém reativar à mão;
- a ordem **não** é garantida (um `updated` pode chegar antes do `created`) e o mesmo aviso pode
  chegar **mais de uma vez**.

## Decisão

1. **A rota só confere, grava e enfileira.** Nada de chamar o ERP ali: responde em milissegundos.
   A parte que fala com o banco roda numa thread (`run_in_threadpool`): no laço de eventos, 50 avisos
   simultâneos seriam atendidos um depois do outro e, com um banco remoto, passariam dos 5 s
   (há um teste que mede isso com um banco lento simulado).
2. **Quando responder erro.** 401 só para assinatura errada; 5xx só se o banco cair (tentar de
   novo resolve). Duplicado, evento sem tratamento e corpo assinado mas malformado recebem **2xx**
   e ficam registrados com o motivo: repetir não conserta, e um erro faria o Bling desativar o webhook.
3. **Assinatura sobre os bytes recebidos**, sem reformatar o JSON (há teste com espaços e ordem de
   chaves fora do padrão).
4. **Uma vez só:** chave única `(provider, companyId, eventId)` com `INSERT … ON CONFLICT DO NOTHING`.
   Repetições só somam em `duplicatas`. A tarefa é enfileirada na mesma transação, só no primeiro.
   Como o esquema do Bling não tem horário assinado, o `eventId` é a única defesa contra reenvio.
5. **Aviso é só um sinal de "o recurso X mudou".** O worker **relê o estado atual na API**
   (`/pedidos/vendas/{id}`, `/estoques/saldos`) em vez de confiar no conteúdo e na ordem dos avisos.
   Avisos atrasados, fora de ordem ou repetidos levam ao mesmo resultado: o estado de agora.
   Se um evento conhecido chegar sem o ID onde esperamos, ele fica com status `sem_id` (e não
   "ignorado"), para o formato real ser conferido logo na primeira entrega.
6. **Agrupar na fila só o que está esperando.** Uma releitura por recurso pendente (índice único
   parcial em `tarefas(tipo, chave)` onde `status = 'pendente'`). Um aviso que chega **durante** a
   releitura ganha outra tarefa; agrupá-lo com a que está rodando perderia a última mudança.
7. **Eco:** o hub recebe `order.created` dos pedidos que ele mesmo criou. Isso só vira linha do tempo
   (`confirmado_no_erp`), nunca um pedido novo. Na etapa 6 vale o mesmo princípio contra laços:
   estoque vai do Bling para a loja; pedido vai da loja para o Bling.
8. **Um caminho e um segredo por origem:** `/webhooks/bling` (client secret real) e
   `/webhooks/bling-falso` (segredo do simulador). Aviso de um ERP que não está ativo é registrado
   e ignorado com 2xx, para o simulador não ficar tentando de novo.

## Consequências

- **Bom:** o hub aguenta repetição e desordem por construção, não por sorte; a demonstração mostra
  50 cópias virando 1 registro.
- **Ruim:** cada aviso custa uma releitura na API (agrupada quando possível) e conta no limite de
  3 req/s.
- **Se o Bling desativar o webhook mesmo assim** (hub fora do ar por dias), a reconciliação diária
  (etapa 7) é a rede de segurança: compara o estoque da loja com o do Bling sem depender de aviso.
- **Conferido só contra o Bling falso:** o Bling real não alcança o `localhost`. O formato da
  assinatura e de `data` segue a documentação; depois do deploy (etapa 9), a primeira entrega real
  será gravada (anonimizada) como fixture e conferida por teste, como foi feito com os pedidos.

## Pendências conhecidas

- ~~**Etapa 8 (painel):** aviso `agrupado` a uma tarefa já reivindicada antes de ser gravado~~
  **Resolvido na etapa 8:** a cada minuto o worker procura avisos `agrupado` com mais de 2 minutos
  cuja chave não tem tarefa viva (pendente, executando ou morta) e enfileira a releitura de novo.
  Ela é idempotente e marca o aviso como `processado`.
- **Etapa 9 (deploy):**
  - o serviço web gratuito do Render dorme depois de 15 minutos sem acesso, e acordar leva mais
    que 5 s: o primeiro aviso depois de um tempo parado vai falhar e depender das novas tentativas
    do Bling. Decidir no deploy (por exemplo, um "ping" para manter acordado, conferindo antes se
    cabe nas horas gratuitas e nas regras do Render);
  - as credenciais padrão do Bling falso (`hub-local` / `segredo-local`) estão no repositório. Na
    demonstração online, exigir valores próprios por variável de ambiente; senão qualquer pessoa
    consegue assinar avisos para `/webhooks/bling-falso` (o estrago é pequeno, porque o hub relê a
    API, mas gasta requisições e polui a linha do tempo);
  - configurar a aba **Webhooks** do aplicativo no Bling com a URL pública do hub.
