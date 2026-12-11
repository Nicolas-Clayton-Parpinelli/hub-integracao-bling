# ADR 0008: Deploy de demonstração em um único serviço grátis

- **Status:** aceita
- **Data:** 10/12/2026
- **Etapa:** 9

## Contexto

O deploy precisa custar zero. Na conta do Nicolas, conferido em 10/12/2026:

- **Render grátis:** só web services têm instância gratuita, sem background worker nem cron. O
  serviço dorme depois de 15 minutos sem acesso e leva cerca de 1 minuto para acordar. As 750 horas
  do mês são do workspace inteiro, e o workspace já tem `sistema-chamados-php` e
  `calculadora-backend`. Quando as horas acabam, todos os serviços grátis param até o mês seguinte.
- **Supabase grátis:** no máximo 2 projetos ativos, e a conta já tem os dois. O banco do hub fica
  num projeto de **outra conta** do Supabase. O projeto pausa depois de 7 dias sem atividade.
- O plano de teste do Bling vence no começo de janeiro. A demonstração pública não pode depender
  dele.

## Decisão

1. **Um web service** (`app/tudo_em_um.py`) com o hub em `/`, o worker numa thread, a loja em
   `/loja` e o Bling falso em `/bling-falso`. O hub fala com a loja e com o simulador pelo loopback
   (`127.0.0.1`). Isso gasta horas de um serviço só, e quem visita espera um único "acordar". No
   compose (local e CI), os quatro continuam separados.
2. **Bling falso no ar, não o real.** O Bling real foi conferido localmente: OAuth, criação de
   pedido, filtro `numerosLojas`, estoque e situações, conforme os ADRs 0003 e 0005.
3. **Sem "ping" para manter acordado.** Um serviço acordado o mês inteiro gasta cerca de 744 das
   750 horas e derrubaria os outros dois projetos do workspace.
4. **A demo recomeça a cada subida.** O Bling falso vive na memória. Com
   `DEMO_RECOMECAR_AO_SUBIR=true` e só com o Bling falso, a subida zera os dados da demonstração e
   conecta o hub ao simulador sozinha. As métricas ficam. O painel avisa isso no topo.
5. **A subida recusa configuração insegura.** Com `AMBIENTE=producao`, o serviço não sobe com
   token curto, segredo padrão do repositório, cookie sem HTTPS ou banco local.
6. **Segredos gerados pelo Render** (`generateValue` no `render.yaml`). Eles nunca passam pelo
   repositório nem pelo chat. Uma `TOKEN_ENCRYPTION_KEY` que não é chave Fernet vira chave por
   SHA-256. A `DATABASE_URL` o Nicolas cola direto no painel do Render.
7. **Banco pelo pooler do Supabase** (Session pooler, IPv4), com pool pequeno (4 + 2) porque API e
   worker dividem o processo. Render e Supabase ficam na mesma região (Virgínia, `us-east-1`),
   porque o Render não tem servidor na América do Sul e o hub faz muitas consultas.
8. **Fechado antes de publicar:**
   - os JSONs `GET /pedidos` e `GET /pedidos/{id}`, que mostram dados do cliente, passam a exigir
     o token;
   - os botões do Bling falso (`/_caos`, `/_reset`...) passam a exigir `MOCK_BLING_ADMIN_TOKEN`;
   - a tela de autorizar do simulador colocava o `state` da URL no HTML sem escapar, o que seria
     um XSS refletido na internet. Corrigido.

## Consequências

- **Ruim:** a primeira visita depois de 15 minutos espera cerca de 1 minuto. Dormindo, a fila e a
  reconciliação também param.
- **Ruim:** os dados da demonstração somem quando o serviço dorme. Quem compra na loja e volta uma
  hora depois não acha o pedido. O aviso no topo do painel explica.
- **Ruim:** durante um deploy, o Render deixa a instância velha e a nova no ar por alguns
  segundos. As duas dividem o banco, mas cada uma tem o seu Bling falso na memória. A nova zera o
  banco e grava um login novo. A velha leva 401 do próprio simulador e falha ao renovar, e o
  painel mostra um "sem resposta" e um 4xx em `/produtos` e em `/oauth/token`. Isso some quando a
  velha desliga e só acontece em deploy (visto em 10/12/2026).
- **Ruim:** não é a topologia de produção. Um processo só divide memória, conexões e falhas. O
  compose mostra a separação certa.
- **Ruim:** o Supabase pausa depois de 7 dias sem visita. Despausar é manual, no painel do Supabase.
- **Ruim:** sem os avisos do Bling real chegando a uma URL pública, a gravação do primeiro webhook
  real como fixture (pendência do ADR 0004) fica para quando houver conta paga ou novo período de
  teste.
- **Bom:** custo zero, sem ameaçar os outros projetos, e a demonstração funciona sempre: caos,
  50 avisos que viram 1, reconciliação com aprovação e o painel.
