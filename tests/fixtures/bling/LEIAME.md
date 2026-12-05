# Respostas da API v3 do Bling

Estes JSON alimentam os testes e servem de contrato para o Bling falso
(`tests/test_contrato_mock.py` falha se o falso não devolver algum campo daqui).

- **Origem:** gravados da API real em 05/12/2026, com a conta de teste do projeto, pelo
  `python -m scripts.gravar_respostas`.
- **Anonimização:** nomes, documentos, e-mails, telefones e endereços viraram `<anonimizado>`.
  Os IDs são da conta de teste e não identificam ninguém.
- `pedidos_vendas.json` está vazio porque a gravação foi feita antes do primeiro pedido.
- Para atualizar: conecte uma conta ativa em `/bling/login` e rode o script de novo.
