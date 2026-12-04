import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.erp.base import ErpUnavailable, Produto
from app.main import app
from app.models import Pedido
from app.pedidos.assinatura import assinar
from app.routes import pedidos as rota

client = TestClient(app)
SEGREDO = "segredo-webhook-teste"


class ErpFalso:
    """Registra as chamadas para conferir o que o hub pediu ao ERP."""

    def __init__(self, catalogo=None, falha=None):
        self.catalogo = catalogo or {"TESTE-CANECA": 501, "TESTE-CAM-P": 502}
        self.falha = falha
        self.buscas, self.contatos, self.pedidos = [], [], []

    def buscar_produto_por_codigo(self, codigo):
        self.buscas.append(codigo)
        pid = self.catalogo.get(codigo)
        return Produto(pid, codigo, codigo, Decimal(1)) if pid else None

    def criar_contato(self, cliente):
        self.contatos.append(cliente)
        return 900 + len(self.contatos)

    def criar_pedido_venda(self, contato_id, itens, numero_loja, data):
        if self.falha:
            raise self.falha
        self.pedidos.append((contato_id, itens, numero_loja))
        return 7000 + len(self.pedidos)


@pytest.fixture
def erp(monkeypatch):
    falso = ErpFalso()
    monkeypatch.setattr(rota, "criar_erp_client", lambda session: falso)
    return falso


def _pedido(id_externo="LOJA-000001", **cliente):
    return {
        "id_externo": id_externo,
        "cliente": {
            "nome": "Ana Souza",
            "email": "ana@exemplo.com",
            "documento": "123.456.789-09",
            **cliente,
        },
        "itens": [
            {
                "sku": "TESTE-CANECA",
                "descricao": "Caneca",
                "quantidade": 2,
                "preco_unitario": "34.50",
            },
            {
                "sku": "TESTE-CAM-P",
                "descricao": "Camiseta",
                "quantidade": 1,
                "preco_unitario": "49.90",
            },
        ],
    }


def _enviar(dados, segredo=SEGREDO):
    corpo = json.dumps(dados).encode()
    return client.post(
        "/webhooks/loja/pedidos",
        content=corpo,
        headers={"Content-Type": "application/json", **assinar(segredo, corpo)},
    )


def test_pedido_valido_e_criado_no_erp(session, erp):
    resp = _enviar(_pedido())
    assert resp.status_code == 202
    assert resp.json()["status"] == "enviado"

    detalhe = client.get(f"/pedidos/{resp.json()['pedido_id']}").json()
    assert detalhe["erp_pedido_id"] == 7001
    assert detalhe["total"] == "118.90"
    assert [e["tipo"] for e in detalhe["eventos"]] == ["recebido", "enviando", "enviado"]

    contato, itens, numero = erp.pedidos[0]
    assert numero == "LOJA-000001"
    assert [(i.produto_id, i.quantidade) for i in itens] == [(501, 2), (502, 1)]
    assert erp.contatos[0].documento == "12345678909"  # a pontuação do CPF foi removida


def test_assinatura_errada_e_recusada(session, erp):
    assert _enviar(_pedido(), segredo="falso").status_code == 401
    assert session.query(Pedido).count() == 0


def test_sem_segredo_configurado_o_hub_recusa(session, erp, monkeypatch):
    monkeypatch.setattr(get_settings(), "loja_webhook_secret", "")
    assert _enviar(_pedido()).status_code == 503


def test_payload_invalido(session, erp):
    dados = _pedido()
    dados["itens"] = []
    assert _enviar(dados).status_code == 422


def test_mesmo_pedido_duas_vezes_gera_um_so(session, erp):
    primeiro = _enviar(_pedido())
    segundo = _enviar(_pedido())
    assert segundo.status_code == 200
    assert segundo.json()["duplicado"] is True
    assert segundo.json()["pedido_id"] == primeiro.json()["pedido_id"]
    assert session.query(Pedido).count() == 1
    assert len(erp.pedidos) == 1


def test_sku_inexistente_vira_erro_permanente(session, erp):
    erp.catalogo.pop("TESTE-CAM-P")
    resp = _enviar(_pedido())
    assert resp.json()["status"] == "erro"
    detalhe = client.get(f"/pedidos/{resp.json()['pedido_id']}").json()
    assert "TESTE-CAM-P" in detalhe["ultimo_erro"]
    assert detalhe["eventos"][-1]["tipo"] == "erro_permanente"


def test_erp_fora_do_ar_vira_erro_temporario(session, erp):
    erp.falha = ErpUnavailable("Bling indisponível (HTTP 503)")
    resp = _enviar(_pedido())
    detalhe = client.get(f"/pedidos/{resp.json()['pedido_id']}").json()
    assert detalhe["status"] == "erro"
    assert detalhe["eventos"][-1]["tipo"] == "erro_temporario"


def test_caches_evitam_buscar_sku_e_criar_contato_de_novo(session, erp):
    _enviar(_pedido("LOJA-000001"))
    _enviar(_pedido("LOJA-000002"))
    assert erp.buscas == ["TESTE-CANECA", "TESTE-CAM-P"]
    assert len(erp.contatos) == 1
    assert len(erp.pedidos) == 2


def test_listagem_e_pedido_inexistente(session, erp):
    _enviar(_pedido())
    assert len(client.get("/pedidos").json()) == 1
    assert client.get("/pedidos/999").status_code == 404
