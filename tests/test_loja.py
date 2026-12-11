import httpx2
import pytest
from fastapi.testclient import TestClient

from app.loja import api as loja_api
from app.loja import main as loja_main
from app.loja import servico
from app.loja.models import LojaPedido, LojaProduto
from app.pedidos.assinatura import verificar

SEGREDO = "segredo-webhook-teste"


class HubFalso:
    def __init__(self, status=202):
        self.status = status
        self.recebidos = []

    def __call__(self, request):
        self.recebidos.append(request)
        if self.status is None:
            raise httpx2.ConnectError("hub fora do ar")
        return httpx2.Response(self.status, json={"pedido_id": 42, "status": "enviado"})


@pytest.fixture
def loja(session, monkeypatch):
    hub = HubFalso()
    original = servico.enviar_ao_hub
    monkeypatch.setattr(
        servico,
        "enviar_ao_hub",
        lambda s, p, transport=None: original(s, p, transport=httpx2.MockTransport(hub)),
    )
    aviso = servico.avisar_cancelamento
    monkeypatch.setattr(
        servico,
        "avisar_cancelamento",
        lambda s, p, transport=None: aviso(s, p, transport=httpx2.MockTransport(hub)),
    )
    with TestClient(loja_main.app, follow_redirects=False) as c:  # "with" roda o semear_catalogo
        yield c, hub, session


def _estoque(session, sku):
    session.expire_all()
    return session.query(LojaProduto).filter_by(sku=sku).one().estoque


def test_catalogo_mostra_produtos_e_esgotado(loja):
    c, _, _ = loja
    html = c.get("/").text
    assert "Caneca Teste 300ml" in html and "R$ 34,50" in html
    assert "Esgotado" in html  # o boné começa com estoque 0


def test_compra_baixa_estoque_e_manda_webhook_assinado(loja):
    c, hub, session = loja
    resp = c.post(
        "/checkout",
        data={"qtd_TESTE-CANECA": "2", "qtd_TESTE-CAM-P": "0", "nome": "Ana", "email": "ana@x.com"},
    )
    assert resp.status_code == 303
    assert _estoque(session, "TESTE-CANECA") == 23

    req = hub.recebidos[0]
    assert verificar(
        SEGREDO, req.content, req.headers["x-loja-timestamp"], req.headers["x-loja-assinatura"]
    )
    corpo = req.read().decode()
    assert '"id_externo": "LOJA-000001"' in corpo and '"quantidade": 2' in corpo

    pedido = session.query(LojaPedido).one()
    assert pedido.envio_hub == "enviado" and pedido.hub_pedido_id == 42
    assert "Pedido entregue ao hub" in c.get(resp.headers["location"]).text


def test_sem_estoque_suficiente_nada_muda(loja):
    c, hub, session = loja
    resp = c.post("/checkout", data={"qtd_TESTE-CAM-P": "13", "nome": "Ana"})
    assert resp.status_code == 422
    assert "Só temos 12" in resp.text
    assert _estoque(session, "TESTE-CAM-P") == 12
    assert hub.recebidos == []


@pytest.mark.parametrize(
    ("dados", "mensagem"),
    [
        ({"nome": "Ana"}, "pelo menos um produto"),
        ({"qtd_TESTE-CANECA": "1", "nome": ""}, "Informe o seu nome"),
        ({"qtd_TESTE-CANECA": "1", "nome": "Ana", "documento": "123"}, "CPF"),
    ],
)
def test_checkout_invalido(loja, dados, mensagem):
    c, _, _ = loja
    resp = c.post("/checkout", data=dados)
    assert resp.status_code == 422 and mensagem in resp.text


def test_hub_fora_do_ar_guarda_pedido_e_permite_reenviar(loja):
    c, hub, session = loja
    hub.status = None
    resp = c.post("/checkout", data={"qtd_TESTE-CANECA": "1", "nome": "Ana"})
    pedido = session.query(LojaPedido).one()
    assert pedido.envio_hub == "falha_envio"
    assert "Reenviar ao hub" in c.get(resp.headers["location"]).text

    hub.status = 202
    c.post(f"/pedidos/{pedido.codigo}/reenviar")
    session.expire_all()
    assert session.query(LojaPedido).one().envio_hub == "enviado"


def test_formato_de_real():
    assert loja_main.brl(1234.5) == "R$ 1.234,50"


def test_sem_segredo_a_loja_nao_envia(loja, monkeypatch):
    from app.config import get_settings

    c, hub, session = loja
    monkeypatch.setattr(get_settings(), "loja_webhook_secret", "")
    c.post("/checkout", data={"qtd_TESTE-CANECA": "1", "nome": "Ana"})
    assert hub.recebidos == []
    assert session.query(LojaPedido).one().envio_hub == "falha_envio"


# --- cancelamento (etapa 10) ------------------------------------------------------------


def _comprar(c, session):
    resp = c.post("/checkout", data={"qtd_TESTE-CANECA": "2", "nome": "Ana"})
    return resp, session.query(LojaPedido).one()


def test_cancelar_devolve_estoque_e_avisa_o_hub_assinado(loja):
    c, hub, session = loja
    antes = _estoque(session, "TESTE-CANECA")
    _, pedido = _comprar(c, session)
    c.post(f"/pedidos/{pedido.codigo}/cancelar")
    assert _estoque(session, "TESTE-CANECA") == antes
    aviso = hub.recebidos[-1]
    assert aviso.url.path.endswith("/cancelamentos")
    cab = aviso.headers
    ts, assinatura = cab["x-loja-timestamp"], cab["x-loja-assinatura"]
    assert verificar(SEGREDO, aviso.content, ts, assinatura, contexto="loja->hub cancelamento")
    assert not verificar(SEGREDO, aviso.content, ts, assinatura)  # não vale como pedido novo
    session.expire_all()
    assert session.query(LojaPedido).one().cancelamento_hub == "enviado"


def test_cancelar_duas_vezes_nao_devolve_duas_vezes(loja):
    c, hub, session = loja
    antes = _estoque(session, "TESTE-CANECA")
    _, pedido = _comprar(c, session)
    c.post(f"/pedidos/{pedido.codigo}/cancelar")
    c.post(f"/pedidos/{pedido.codigo}/cancelar")
    assert _estoque(session, "TESTE-CANECA") == antes
    assert sum(r.url.path.endswith("/cancelamentos") for r in hub.recebidos) == 1


def test_cancelamento_com_hub_fora_do_ar_pode_ser_reenviado(loja):
    c, hub, session = loja
    _, pedido = _comprar(c, session)
    hub.status = None
    c.post(f"/pedidos/{pedido.codigo}/cancelar")
    session.expire_all()
    assert session.query(LojaPedido).one().cancelamento_hub == "falha"
    hub.status = 200
    c.post(f"/pedidos/{pedido.codigo}/cancelar")  # o mesmo botão avisa de novo
    session.expire_all()
    assert session.query(LojaPedido).one().cancelamento_hub == "enviado"


def test_pedido_cancelado_nao_vai_mais_ao_hub(loja):
    c, hub, session = loja
    hub.status = None
    _, pedido = _comprar(c, session)  # o envio falhou
    hub.status = 404  # o hub nunca recebeu este pedido
    c.post(f"/pedidos/{pedido.codigo}/cancelar")
    session.expire_all()
    assert session.query(LojaPedido).one().cancelamento_hub == "enviado"  # nada a cancelar lá
    hub.status = 202
    enviados = len(hub.recebidos)
    c.post(f"/pedidos/{pedido.codigo}/reenviar")
    assert len(hub.recebidos) == enviados  # reenviar não manda pedido cancelado
    assert loja_api._pendentes_hub(session, "TESTE-CANECA") == 0  # não desconta da vitrine


@pytest.mark.parametrize("status", [404, 401, 500])
def test_pedido_que_o_hub_nao_aceitou_fica_para_reenviar(loja, status):
    """Com HUB_WEBHOOK_URL errada o hub responde 404: o pedido não pode virar "enviado"."""
    c, hub, session = loja
    hub.status = status
    c.post("/checkout", data={"qtd_TESTE-CANECA": "1", "nome": "Ana"})
    session.expire_all()
    assert session.query(LojaPedido).one().envio_hub == "falha_envio"
