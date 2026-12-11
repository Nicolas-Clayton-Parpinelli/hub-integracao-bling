# ADR 0009: Segurança na borda do serviço publicado

- **Status:** aceita
- **Data:** 10/12/2026
- **Etapa:** 10 (depois da banca de juízes)

## Contexto

O juiz de segurança (nota 7,2) não achou nada crítico, mas apontou nove problemas num serviço que já está na
internet: leituras públicas, IDOR na loja, falta de limite de taxa e de tamanho, OAuth sem vínculo com quem
começou o login, rotas do simulador abertas, falta de cabeçalhos, 500 com caractere não ASCII e texto da URL
refletido na tela pública.

## Decisão

1. **Tudo no hub exige token, salvo o que é público de propósito:** `/`, `/health`, `/saude`, os avisos
   assinados com HMAC e `/bling/callback`. O `/bling/login` não pede token, mas exige a sessão de admin
   do painel (item 2). Um teste percorre **todas** as rotas e falha se
   alguma nova esquecer o token. Ele também desce nos routers incluídos e falha se enxergar poucas rotas.
2. **Conexão com o Bling:** `/bling/login` exige a sessão do painel. O `state` fica num cookie
   `HttpOnly; SameSite=Lax` do navegador que começou, e o callback só aceita o `state` desse mesmo navegador,
   o que bloqueia o login-CSRF. O cookie do painel passou de `path=/painel` para `path=/`.
3. **Loja sem IDOR:** o endereço do pedido usa um código aleatório (`token_urlsafe`), não o id sequencial.
4. **Borda (`app/protecao.py`), num middleware só para hub, loja e Bling falso:**
   - corpo de no máximo 256 KB, inclusive sem `Content-Length`;
   - limite por IP: 10 por minuto em `POST /loja/checkout`, `POST /painel/entrar` e `GET /bling/login`. O IP
     vem do `X-Forwarded-For` só com `CONFIAR_X_FORWARDED_FOR=true`, ligado no Render;
   - CSP sem JavaScript, `frame-ancestors 'none'`, `nosniff`, `Referrer-Policy`, e HSTS quando há HTTPS.
5. **Bling falso:** todas as rotas `/_*` que mudam algo, e também `GET /_webhooks`, exigem token. Em produção,
   token vazio **fecha**. O simulador responde 404 quando o hub usa o Bling real.
6. **Comparações HMAC em bytes:** um cabeçalho não ASCII agora dá 401, e não 500.
7. **A tela pública de entrar não mostra texto da URL,** só mensagens de uma lista fixa. O checkout limita
   nome e e-mail ao tamanho das colunas.

## Consequências

- **Ruim:** o limite de taxa fica na memória de cada processo. Com várias instâncias, ele vale por instância, e
  o certo seria limitar na borda (proxy ou CDN).
- **Ruim:** o `/docs` do hub continua público. O código está no GitHub, então esconder o mapa das rotas não
  protegeria nada, e o `/docs` ajuda quem avalia o projeto.
- **Ruim:** a sessão do painel não pode ser revogada antes das 12 h. Só trocar o `ADMIN_TOKEN` derruba todas.
- **Ruim:** CPF e e-mail continuam em texto no banco. O painel não mostra nenhum dos dois, e para o
  visitante mascara o nome (ADR 0007), mas não há criptografia por coluna nem prazo de retenção
  para dados pessoais. O banco tem RLS ligado em todas as tabelas (migração 0011), o que fecha a
  API REST do Supabase.
- **Bom:** a regra "token em tudo" é testada automaticamente, então uma rota nova não escapa por esquecimento.
