# ADR 0006: Reconciliação diária com correção segura e aprovação

- **Status:** aceita
- **Data:** 10/12/2026
- **Etapa:** 7

## Contexto

A sincronização da etapa 6 reage a eventos: compra na loja, aviso do Bling, ressincronização
manual. O que acontece fora desses eventos passa despercebido:

- alguém altera o estoque direto na loja;
- o Bling muda sem aviso. Até a etapa 9 nenhum webhook chega ao `localhost`, e um aviso pode
  se perder depois de 3 dias de falhas. Um "Lançar estoque" manual no Bling é exatamente esse
  caso (visto no Bling real em 10/12/2026).

O plano pede uma comparação diária que corrija o que é seguro e deixe o resto para alguém aprovar.

## Decisão

1. **Regra do que é seguro** (a mesma do ADR 0005: errar só para vender de menos):
   - **loja com mais estoque do que a conta:** corrige na hora, para baixo;
   - **loja com menos estoque do que a conta:** fica `pendente` até alguém aprovar;
   - **preço diferente:** fica `pendente`, porque é dinheiro e a diferença não tem explicação;
   - **SKU só de um lado:** só informa.
2. **Igual com igual:** a loja mostra `disponível do hub − vendas que ainda não entregou ao hub`.
   A API da loja passou a devolver essas vendas (`pendentes_hub`), e a conta usa o mesmo número.
   Os preços são comparados em centavos, então `34.5` e `34.50` contam como iguais.
3. **De onde veio a diferença:** cada divergência registra uma `origem_provavel`, comparando
   três leituras: o ERP agora, o último saldo que o hub gravou e a loja. Os valores possíveis
   são `erp_mudou_sem_aviso`, `loja_alterada_por_fora`, `sem_historico` e `desconhecida`.
4. **A trava:** enquanto houver pendência de estoque para um SKU, o recálculo de rotina (compra,
   aviso, ressincronização) **pode baixar a loja, mas não subir**. Sem isso, a próxima compra
   daquele SKU aplicaria sem aprovação o aumento que estava esperando. Com pendência de preço,
   o recálculo de preço não mexe na loja.
5. **Aprovar não aplica o valor guardado,** porque ele pode ter ficado velho. A aprovação libera a
   trava e enfileira um recálculo, que usa o ERP daquele momento. A decisão vale para todas as
   pendências do mesmo SKU e campo, inclusive as de rodadas anteriores. Ela é um `UPDATE …
   WHERE acao = 'pendente'`, então um clique duplo devolve 409 em vez de decidir duas vezes.
   **Rejeitar** deixa a loja como está e libera a trava.
6. **Rodada espalhada:** uma tarefa lista os SKUs da loja e do ERP e enfileira uma tarefa por SKU
   (`reconciliacao:<rodada>:<sku>`). Cada tarefa cabe no lease, tem novas tentativas e, se falhar
   demais, vai para a fila de mortos. A retentativa não duplica nada, porque existe um registro
   único por (rodada, SKU, campo). Se já houver recálculo do SKU na fila, a rodada registra
   `em_andamento` e não decide, para não gerar alarme falso.
7. **Agendamento:** o worker confere a cada minuto. Depois de `RECONCILIACAO_HORA` (padrão 3h,
   no fuso de São Paulo), cria a rodada do dia uma vez só. O índice único por dia impede rodada
   dupla em reinícios ou com dois workers. "Na primeira chance depois das 3h", e não "às 3h em
   ponto", porque o plano grátis do Render dorme.

## Consequências

- **Ruim:** uma entrada de mercadoria legítima no Bling, sem aviso, fica esperando alguém
  aprovar. Até lá a loja vende de menos. É o preço da regra "nunca vender a mais".
- **Ruim:** com um `ADMIN_TOKEN` só, o "quem aprovou" é o nome informado, não uma identidade
  comprovada. Usuários com login ficam fora do escopo.
- **Ruim:** rejeitar só segura até o próximo evento. Depois disso, o recálculo segue o ERP de
  novo. Se a diferença continuar, a rodada seguinte aponta outra vez.
- **Ruim:** cada SKU custa umas três leituras no ERP (saldo, preço, situação dos pedidos em
  aberto). Com o limite de 3 req/s, mil SKUs levam vários minutos. Isso é aceitável numa vez por
  dia, mas chamadas em lote ficam para quando o catálogo crescer.
- **Ruim:** a `origem_provavel` é um palpite. Ela compara com o último saldo gravado, e duas
  mudanças seguidas podem confundir o diagnóstico. A ação decidida não depende dela.
- **Ruim:** no Render, se o serviço passar o dia todo dormindo, a rodada não roda. A etapa 9
  decidiu **não** acordar o serviço com ping, porque as horas grátis são do workspace inteiro
  (ADR 0008): a rodada roda na primeira vez que ele acorda depois das 3h.
- **Bom:** a loja nunca sobe sozinha por uma diferença sem explicação, e o registro guarda quem
  decidiu e quando.

## Demonstração

O Bling falso tem `POST /_estoque_sem_aviso`, que muda o saldo sem mandar webhook. O passo 10 do
`scripts/e2e_compose.sh` faz o roteiro completo:

1. muda o estoque "por fora" nos dois lados;
2. roda a reconciliação: a caneca volta sozinha e a camiseta espera aprovação;
3. faz uma compra no meio, e a trava segura;
4. aprova, e a loja recebe o valor certo.
