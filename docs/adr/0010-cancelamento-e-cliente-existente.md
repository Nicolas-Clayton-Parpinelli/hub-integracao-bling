# ADR 0010: Cancelamento de ponta a ponta e cliente que já existe no ERP

- **Status:** aceita
- **Data:** 10/12/2026
- **Etapa:** 10 (depois da banca de juízes)

## Contexto

Até a etapa 9 o hub só sabia criar pedidos. Dois casos comuns ficavam de fora:

1. **Cancelamento.** Um pedido cancelado na loja continuava reservando estoque e seguia
   aberto no Bling.
2. **Cliente que já existe no Bling.** O contato era sempre criado. Com um CPF já cadastrado
   (por exemplo, por outro canal), o Bling recusa a criação e o pedido pago ia para a fila
   de mortos.

## Decisão

**Cancelamento**

- A loja avisa o hub em `POST /webhooks/loja/pedidos/cancelamentos`, com HMAC e um
  **contexto próprio** (`loja->hub cancelamento`). Assim, uma assinatura de pedido novo não
  vale como cancelamento, e vice-versa.
- O hub marca o pedido como `cancelado` na hora. Pedido cancelado não reserva, então o
  recálculo devolve o estoque à loja sem esperar o Bling. Aviso repetido responde 200 e não
  faz nada.
- Uma tarefa da fila (`cancelar_pedido_no_erp`) muda a situação do pedido no Bling para
  Cancelado (`PATCH /pedidos/vendas/{id}/situacoes/{idSituacao}`), com as mesmas novas
  tentativas de qualquer chamada ao ERP.
- **Corrida com o envio**, em três casos:
  - Se o envio ainda não começou, a tarefa é concluída e nada é criado no Bling.
  - Se o envio está rodando, o cancelamento espera (`EnvioEmAndamento`, que a fila trata
    como falha temporária).
  - Se o pedido é criado no Bling depois do cancelamento, ele continua `cancelado` aqui, e a
    tarefa o cancela lá também.
- A trava do pedido é `FOR NO KEY UPDATE`. A transação do envio grava eventos do pedido
  (chave estrangeira, que segura `FOR KEY SHARE`) e fica aberta durante a chamada ao ERP.
  Com um `FOR UPDATE`, o aviso de cancelamento da loja ficaria esperando o Bling responder.
- Na loja, cancelar trava a linha do pedido, para que dois cliques não devolvam os itens duas
  vezes. O hub é avisado mesmo que o envio tenha "falhado", porque a resposta pode ter se
  perdido com o pedido já lá. O 404 do hub ("nunca recebi") conta como resolvido.

**Cliente existente**

- A ordem é: cache local, depois busca no Bling por CPF/CNPJ (`GET /contatos?numeroDocumento=`),
  e só então criação.
- O cache é gravado e confirmado na hora, numa sessão própria. Se a criação do pedido falhar
  depois, a nova tentativa não cria um segundo contato.

## Pendente de confirmar no Bling real

O hub roda contra o Bling falso (ADR 0001). Antes de ligar no Bling de verdade, falta
conferir:

- O **id da situação "Cancelado"** na conta. No falso é 12 (`ERP_SITUACAO_CANCELADO`). As
  situações variam por conta: consultar em `GET /situacoes/modulos`.
- Se o filtro `numeroDocumento` em `GET /contatos` faz busca exata. O cliente já confere o
  campo na resposta, para não aceitar um contato parecido.
- Se cancelar um pedido **Atendido** devolve o estoque. Isso depende da configuração da
  transição na conta ("Estornar estoque"), não do hub.

## Fora do escopo (declarado como limitação)

Frete, desconto por pedido e mais de um depósito. O pedido vai ao Bling só com os itens e o
preço unitário.
