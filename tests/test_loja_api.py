"""API da loja que o hub usa, falando com o cliente REAL do hub (sem loja falsa)."""

import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.canal.loja import LojaClient, ProdutoNaoExisteNaLoja
from app.loja import main as loja_main
from app.loja.models import LojaPedido, LojaPedidoItem, LojaProduto
from app.pedidos.assinatura import assinar

SEGREDO = "segredo-webhook-teste"


@pytest.fixture
def loja(session):
    with TestClient(loja_main.app) as c:  # "with" roda o semear_catalogo
        yield c, LojaClient(transport=c._transport), session


def _estoque(session, sku):
    session.expire_all()
    return session.query(LojaProduto).filter_by(sku=sku).one().estoque


def _pedido_da_loja(session, sku, qtd, envio_hub):
    p = LojaPedido(cliente_nome="Ana", total=Decimal(0), envio_hub=envio_hub)
    p.itens.append(LojaPedidoItem(sku=sku, nome=sku, quantidade=qtd, preco=Decimal(1)))
    session.add(p)
    session.commit()


def test_cliente_do_hub_lista_e_atualiza(loja):
    _, cliente, session = loja
    assert set(cliente.listar_skus()) == {"TESTE-CAM-P", "TESTE-CANECA", "TESTE-BONE"}
    r = cliente.atualizar_produto("TESTE-CANECA", disponivel_erp=19, preco=Decimal("39.90"))
    assert r["estoque"] == 19 and r["preco"] == "39.90"
    assert _estoque(session, "TESTE-CANECA") == 19


def test_loja_desconta_os_pedidos_que_o_hub_ainda_nao_confirmou(loja):
    _, cliente, session = loja
    _pedido_da_loja(session, "TESTE-CANECA", 2, "falha_envio")  # o hub não sabe deste
    _pedido_da_loja(session, "TESTE-CANECA", 5, "enviado")  # o hub já conta este
    r = cliente.atualizar_produto("TESTE-CANECA", disponivel_erp=20)
    assert r["estoque"] == 18 and r["descontado_pedidos_nao_confirmados"] == 2


def test_nunca_fica_negativo(loja):
    _, cliente, session = loja
    _pedido_da_loja(session, "TESTE-CANECA", 7, "pendente")
    assert cliente.atualizar_produto("TESTE-CANECA", disponivel_erp=3)["estoque"] == 0


def test_sku_desconhecido(loja):
    _, cliente, _ = loja
    with pytest.raises(ProdutoNaoExisteNaLoja):
        cliente.atualizar_produto("NAO-EXISTE", disponivel_erp=1)


def test_sem_assinatura_ou_assinatura_de_outra_rota_e_recusada(loja):
    c, _, session = loja
    corpo = json.dumps({"disponivel_erp": 999}).encode()
    assert c.put("/api/produtos/TESTE-CANECA", content=corpo).status_code == 401

    outra = assinar(
        SEGREDO, corpo, contexto="hub->loja PUT /api/produtos/TESTE-BONE", prefixo="X-Hub"
    )
    r = c.put("/api/produtos/TESTE-CANECA", content=corpo, headers=outra)
    assert r.status_code == 401

    da_loja = assinar(SEGREDO, corpo)  # assinatura no sentido loja->hub
    cab = {
        "X-Hub-Timestamp": da_loja["X-Loja-Timestamp"],
        "X-Hub-Assinatura": da_loja["X-Loja-Assinatura"],
    }
    assert c.put("/api/produtos/TESTE-CANECA", content=corpo, headers=cab).status_code == 401
    assert _estoque(session, "TESTE-CANECA") == 25


def test_hub_le_um_produto_com_as_vendas_ainda_nao_entregues(loja):
    _, cliente, session = loja
    _pedido_da_loja(session, "TESTE-CAM-P", 2, envio_hub="pendente")
    _pedido_da_loja(session, "TESTE-CAM-P", 5, envio_hub="enviado")
    produto = cliente.obter_produto("TESTE-CAM-P")
    assert produto["pendentes_hub"] == 2
    assert {p["sku"]: p["pendentes_hub"] for p in cliente.listar_produtos()}["TESTE-CAM-P"] == 2
    assert cliente.obter_produto("NAO-EXISTE") is None


def test_metricas_da_loja_nao_viram_uma_linha_por_sku(loja, monkeypatch):
    from app import metricas

    novo = metricas.Coletor()
    monkeypatch.setattr(metricas, "COLETOR", novo)
    _, cliente, _ = loja
    cliente.obter_produto("TESTE-CAM-P")
    cliente.obter_produto("TESTE-CANECA")
    assert {chave[2] for chave in novo._somas} == {"GET /api/produtos/{sku}"}
