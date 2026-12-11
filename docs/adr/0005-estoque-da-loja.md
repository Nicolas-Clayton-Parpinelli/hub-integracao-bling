# ADR 0005: Estoque da loja = saldo no ERP − reservas

- **Status:** aceita
- **Data:** 05/12/2026
- **Etapa:** 6

## Contexto

A primeira ideia seria copiar o saldo do Bling para a loja. Na conta real de teste, isso
**devolveria as vendas da loja**: depois do pedido `LOJA-000001` (1 camiseta e 2 canecas, situação
6 = Em aberto), o Bling continuou com 12 e 25, tanto no saldo físico quanto no virtual
(`tests/fixtures/bling/estoques_saldos.json`). No Bling, quem baixa o estoque é a transição de
situação configurada para isso (normalmente Em aberto → Atendido, com "Lançar estoque" no
Gerenciador de transições). Cada conta configura do seu jeito.

## Decisão

1. **Fórmula:** `disponível = saldo virtual no ERP − reservas`, recalculada do zero a cada vez
   (nunca "soma 1, tira 1"). Avisos repetidos, fora de ordem ou perdidos levam ao mesmo número.
2. **Reservas** são os pedidos da loja que o ERP ainda não descontou:
   - ainda não chegaram ao ERP: na fila, aguardando login ou na fila de mortos (o cliente comprou);
   - chegaram, mas estão numa situação que não baixa estoque. As que **não** reservam são
     configuráveis (`ESTOQUE_SITUACOES_SEM_RESERVA`, padrão `9,12`: Atendido e Cancelado). Situação
     desconhecida reserva. A situação é **relida** na API a cada recálculo, sem esperar aviso.
   - `ERP_RESERVA_PEDIDOS_EM_ABERTO=true` para contas em que o próprio ERP já desconta os em aberto.
3. **Regra de ouro:** num erro passageiro, o número pode sair **menor** que o real, nunca maior.
   Exemplos: se a situação não pode ser relida, nada é mandado à loja (a tarefa tenta de novo); se o
   ERP lançar o estoque antes de o hub saber que o pedido virou Atendido, o pedido conta duas vezes
   por alguns segundos (vende de menos).
4. **A corrida do checkout:** um valor calculado antes de uma venda pode chegar à loja depois dela.
   Dois mecanismos fecham isso:
   - cada pedido novo enfileira o recálculo dos seus SKUs **na mesma transação**; como a fila só
     agrupa tarefas pendentes, sempre há um recálculo novo depois de um valor velho;
   - ao receber o número, a loja desconta os pedidos dela que o hub ainda não confirmou
     (`envio_hub != 'enviado'`), porque o hub não tem como saber deles.
   O teste `test_venda_no_meio_do_calculo_e_corrigida_pela_tarefa_seguinte` faz exatamente essa
   intercalação.
5. **Sentido único, sem laço:** estoque e preço vão do ERP para a loja; pedidos vão da loja para o
   ERP. O hub nunca escreve estoque no ERP.
6. **A loja é um canal separado:** o hub fala com ela por uma API assinada (HMAC com timestamp, com
   o contexto "hub->loja MÉTODO ROTA", para uma assinatura não servir em outro sentido ou rota),
   atrás de uma interface (`LojaClient`), como faz com o ERP.
7. **Gatilhos de recálculo:** aviso de estoque, aviso de pedido (a situação pode ter mudado), pedido
   novo na loja e a ressincronização total (`POST /estoque/ressincronizar`). Preço: aviso de produto.

## Consequências

- **Bom:** a loja não vende o que já foi vendido e ainda não saiu do saldo do ERP. O teste de aceite
  usa os números da conta real (12 − 3 = 9 e 25 − 6 = 19) num ERP falso.
- **Conferido no Bling real (05/12/2026): a conta de teste NÃO lança estoque no Atendido.** O pedido
  `LOJA-000001` foi para Atendido (9) e o saldo continuou 12/25. No Bling, "Lançar estoque" é uma ação
  manual do pedido, ou uma ação configurada no Gerenciador de transições. Com o padrão `9,12` e a conta
  sem essa transição, o hub liberaria a reserva sem baixa no ERP e a loja venderia a mais (10 e 21).
  Por isso o padrão só vale se a transição Em aberto → Atendido tiver "Lançar estoque". Sem isso, usar
  `ESTOQUE_SITUACOES_SEM_RESERVA=12`, aceitando vender de menos depois de cada lançamento manual.
  **Resolvido em 10/12/2026:** a conta de teste passou a ter "Lançar estoque" na transição
  Em aberto → Atendido, e o estoque do `LOJA-000001` foi lançado manualmente (saldo 11/23).
  Ainda falta "Estornar estoque" em Atendido → Cancelado; sem isso, cancelar um pedido já atendido
  faz a loja vender de menos, nunca a mais.
- **Ruim:** cada recálculo relê a situação dos pedidos ainda em aberto daquele SKU. Com muitos pedidos
  em aberto, são mais chamadas (limitadas a 3 req/s). Aceitável no volume do projeto.
- **Ruim:** se a conta usar uma situação personalizada que já baixa estoque e ela não estiver em
  `ESTOQUE_SITUACOES_SEM_RESERVA`, a loja vende de menos até a configuração ser ajustada. O gravador
  lista as situações da conta para conferir.

## Pendências conhecidas

- **Sem avisos do Bling no `localhost` (até a etapa 9):** no modo real local, só compras e a
  ressincronização disparam o recálculo. Estoque mexido direto no Bling só chega à loja depois de
  `POST /estoque/ressincronizar`. A etapa 7 (reconciliação diária) roda isso todo dia.
- **Pedido reaberto:** uma situação final (ex.: Atendido) não é relida de novo. Se alguém reabrir o
  pedido no Bling, a reserva só volta com o aviso de pedido (etapa 9). Até lá, pode vender de mais
  nesse caso raro.

## Revisão da etapa 10 (juiz de concorrência)

Duas janelas deixavam a loja com estoque **a mais** por alguns segundos, contra a regra deste ADR:

1. **Ordem das leituras.** O recálculo lia o saldo antes das reservas. Um pedido faturado entre as duas
   leituras saía das reservas sem ter saído do saldo já lido. Agora o hub lê as reservas primeiro e o
   saldo depois, e o erro, se houver, é para menos.
2. **Valor atrasado.** A conta do hub podia chegar à loja depois de ela confirmar uma venda. Nesse
   momento a venda já não aparecia nas "não entregues" e não estava na conta do hub. Agora o hub envia
   `calculado_em`, e a loja desconta também as vendas confirmadas depois desse instante, gravadas em
   `loja_pedidos.confirmado_hub_em`. Os dois lados usam o relógio do mesmo Postgres. Com bancos
   separados, seria preciso um número de versão em vez de horário.
