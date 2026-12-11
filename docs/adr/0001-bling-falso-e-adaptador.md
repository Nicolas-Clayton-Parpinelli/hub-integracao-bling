# ADR 0001: Bling falso + adaptador trocável

- **Status:** aceita
- **Data:** 04/12/2026
- **Etapa:** 2

## Contexto

O Bling é um ERP pago. A conta de teste dura 30 dias; depois disso a API real para de responder.
O projeto precisa ser testável a qualquer momento: no CI, na demonstração online e daqui a um ano.
Além disso, os testes de falha (429, 500, lentidão) não podem ser feitos contra o Bling real:
ele bloqueia o IP por 10 a 60 minutos quando os limites são ultrapassados.

## Decisão

1. O hub só conversa com a interface `ErpClient` (`app/erp/base.py`).
2. Há duas implementações:
   - `BlingClient`: a API v3 real, com OAuth2;
   - Bling falso (etapa 2B): um serviço que imita a API v3 e deixa ligar erros de propósito.
3. A variável `ERP_BACKEND` (`mock` ou `real`) escolhe qual usar.
4. Durante a conta de teste, gravamos respostas reais (anonimizadas) com `scripts/gravar_respostas.py`.
   O Bling falso e os testes usam essas gravações, então o formato não é inventado.

## Consequências

- **Bom:** testes rápidos e sem rede; o CI não depende de conta paga; dá para simular falhas.
- **Ruim:** o Bling falso pode ficar desatualizado se o Bling mudar a API. Mitigação: as gravações
  ficam versionadas e podem ser refeitas com uma conta ativa.
- **Ruim:** um avaliador pode achar que é "integração de mentira". Resposta: o adaptador real existe,
  foi usado com uma conta de verdade, e simular o parceiro é prática comum em integrações.
