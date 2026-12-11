"""Formato das chaves da fila: quem monta e quem lê não podem divergir."""

import pytest

from app.fila import chaves as c
from app.pedidos.servico import classificar_erro


@pytest.mark.parametrize("sku", ["TESTE-CANECA", "KIT:2UN", "50%_OFF"])
def test_ida_e_volta_com_sku_estranho(sku):
    assert c.ler_chave_estoque(c.chave_estoque_sku(sku)) == c.AlvoDoEstoque(sku=sku)
    assert c.ler_chave_sku_da_rodada(c.chave_sku_da_rodada(7, sku)) == (7, sku)


def test_ida_e_volta_por_id():
    assert c.ler_chave_estoque(c.chave_estoque_id(31)) == c.AlvoDoEstoque(erp_produto_id=31)
    assert c.ler_chave_preco(c.chave_preco_id(31)) == 31
    assert c.ler_chave_pedido(c.chave_pedido(9)) == 9
    assert c.ler_chave_rodada(c.chave_rodada(4)) == 4


@pytest.mark.parametrize(
    ("ler", "chave"),
    [
        (c.ler_chave_estoque, "estoque:cor:azul"),
        (c.ler_chave_estoque, "estoque:id:abc"),
        (c.ler_chave_estoque, "estoque:sku:"),
        (c.ler_chave_preco, "preco:sku:X"),
        (c.ler_chave_pedido, "pedido:"),
        (c.ler_chave_pedido, "estoque:7"),
        (c.ler_chave_rodada, "reconciliacao:1:SKU"),
        (c.ler_chave_sku_da_rodada, "reconciliacao:x:SKU"),
    ],
)
def test_chave_fora_do_formato_e_erro_permanente(ler, chave):
    with pytest.raises(c.ChaveInvalida) as erro:
        ler(chave)
    assert classificar_erro(erro.value) == "permanente"  # morre e aparece no painel
