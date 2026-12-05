# ADR 0003: Novas tentativas, fila de mortos e como não duplicar pedido

- **Status:** aceita
- **Data:** 05/12/2026

## Contexto

O Bling pode responder 429 (limite), 5xx, demorar mais que o timeout ou recusar um dado.
Tentar de novo resolve alguns casos e piora outros. O maior risco é tentar de novo uma criação que
**já deu certo** e cuja resposta se perdeu: o pedido seria criado duas vezes no ERP.

## Decisão

**Classificação de cada falha** (`servico.classificar_erro`):

| Tipo | Exemplos | O que a fila faz |
|---|---|---|
| `temporario` | 5xx, rede, timeout, erro inesperado | tenta de novo com espera crescente |
| `limite` | 429 | igual, mas nunca antes de `FILA_PISO_429_S` (15 s) |
| `permanente` | SKU inexistente, dado recusado (4xx) | vai direto para a fila de mortos |
| `login` | sem token, refresh recusado, teste do Bling acabou | pausa 5 min **sem gastar tentativa** |

O caso `login` é da conta inteira, não do pedido: sem ele, o fim da conta de teste mandaria todos os
pedidos para a fila de mortos. O `/bling/status` mostra quantos pedidos estão aguardando login.

**Espera entre tentativas:** `base × 2^(n−1)`, com teto, e *equal jitter* (metade fixa, metade
sorteada). O sorteio evita que muitos pedidos que falharam juntos voltem todos no mesmo segundo e
derrubem a API de novo. Os valores são configuráveis (`FILA_*`); no CI ficam em segundos.

**Fila de mortos:** depois de `FILA_MAX_TENTATIVAS` (8) ou de um erro permanente, a tarefa fica como
`morta`. `POST /fila/tarefas/{id}/reprocessar` (com `X-Admin-Token`) zera as tentativas e a devolve.

**Não duplicar:** antes de criar, o hub procura no ERP um pedido com o mesmo número da loja
(`numerosLojas[]`). Se achar, usa esse id. O adaptador confere o campo `numeroLoja` de cada resultado
em vez de confiar só no filtro. Há um teste que perde a resposta de propósito depois de o Bling falso
criar o pedido e verifica que continua existindo **um** pedido; sem a busca, o teste falha com dois.

## Consequências

- **Bom:** falhas passageiras se resolvem sozinhas; nenhuma falha permanente fica tentando para
  sempre; o fim do token não destrói a fila.
- **Ruim:** cada envio faz uma consulta a mais ao ERP (a busca). Com o limite de 3 req/s, isso reduz
  a vazão; aceitamos em troca de nunca duplicar pedido.
- **Pendente de confirmação no Bling real:** a busca foi provada contra o Bling falso. No real, ela
  depende de dois fatos ainda não conferidos: o resumo da lista trazer o campo `numeroLoja` e o filtro
  `numerosLojas[]` funcionar. O gravador (`scripts/gravar_respostas.py`) agora confere os dois e avisa
  se falharem. Até essa conferência, a garantia de não duplicar vale para o Bling falso.
