import pytest

from app.config import get_settings
from app.fila import worker
from app.models import Pedido, Tarefa
from tests.ajuda_fila import (
    ErpFalso,
    client,
    drenar,
    enviar_webhook,
    eventos,
    pedido_da_loja,
    tarefas_de,
)


@pytest.fixture
def erp(monkeypatch):
    falso = ErpFalso()
    monkeypatch.setattr(worker, "criar_erp_client", lambda sessao: falso)
    return falso


def test_webhook_responde_na_hora_e_so_enfileira(session, erp):
    resp = enviar_webhook(pedido_da_loja())
    assert resp.status_code == 202
    assert resp.json()["status"] == "na_fila"
    assert erp.criacoes == 0  # o webhook não fala com o ERP
    assert (
        session.query(Tarefa).filter_by(pedido_id=resp.json()["pedido_id"]).one().status
        == "pendente"
    )


def test_worker_envia_o_pedido(session, erp):
    pid = enviar_webhook(pedido_da_loja()).json()["pedido_id"]
    assert worker.processar_uma() is True

    detalhe = client.get(f"/pedidos/{pid}", headers={"X-Admin-Token": "admin-teste"}).json()
    assert detalhe["status"] == "enviado" and detalhe["erp_pedido_id"] == 7001
    assert detalhe["total"] == "118.90"
    assert eventos(pid) == ["recebido", "enviando", "enviado"]
    drenar()  # recálculos de estoque das 2 SKUs
    assert worker.processar_uma() is False  # fila vazia


def test_assinatura_errada_e_recusada(session, erp):
    assert enviar_webhook(pedido_da_loja(), segredo="falso").status_code == 401
    assert session.query(Pedido).count() == 0


def test_sem_segredo_configurado_o_hub_recusa(session, erp, monkeypatch):
    monkeypatch.setattr(get_settings(), "loja_webhook_secret", "")
    assert enviar_webhook(pedido_da_loja()).status_code == 503


def test_payload_invalido(session, erp):
    dados = pedido_da_loja()
    dados["itens"] = []
    assert enviar_webhook(dados).status_code == 422


def test_mesmo_pedido_duas_vezes_gera_um_pedido_e_uma_tarefa(session, erp):
    primeiro = enviar_webhook(pedido_da_loja())
    segundo = enviar_webhook(pedido_da_loja())
    assert segundo.status_code == 200 and segundo.json()["duplicado"] is True
    assert segundo.json()["pedido_id"] == primeiro.json()["pedido_id"]
    assert session.query(Pedido).count() == 1
    assert tarefas_de("enviar_pedido") == 1


def test_caches_evitam_buscar_sku_e_criar_contato_de_novo(session, erp):
    enviar_webhook(pedido_da_loja("LOJA-000001"))
    enviar_webhook(pedido_da_loja("LOJA-000002"))
    while worker.processar_uma():
        pass
    assert erp.buscas == ["TESTE-CANECA", "TESTE-CAM-P"]
    assert len(erp.contatos) == 1
    assert erp.criacoes == 2


def test_listagem_e_pedido_inexistente(session, erp):
    enviar_webhook(pedido_da_loja())
    admin = {"X-Admin-Token": "admin-teste"}
    assert len(client.get("/pedidos", headers=admin).json()) == 1
    assert client.get("/pedidos/999", headers=admin).status_code == 404
