"""Fila + adaptador real + Bling falso. Os dois cenários que gerariam dado errado em silêncio:
1. renovar o token no meio da tarefa (commit no meio) não pode liberar a tarefa a outro worker;
2. resposta perdida depois de o ERP criar o pedido (timeout) não pode duplicar o pedido."""

from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.erp import bling_oauth, token_store
from app.erp.bling_client import BlingClient, LimitadorDeTaxa
from app.fila import fila, worker
from app.mock_bling import main as mock
from app.mock_bling.estado import Estado
from app.models import ErpToken, Pedido
from tests.ajuda_fila import enviar_webhook, eventos, pedido_da_loja, vencer_esperas


class SemEspera(LimitadorDeTaxa):
    def aguardar(self):
        pass


@pytest.fixture
def bling(session, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "erp_backend", "mock")
    monkeypatch.setattr(s, "mock_bling_url_interna", "http://testserver")
    mock.app.state.estado = Estado(semente=3, limite_por_segundo=1000)
    navegador = TestClient(mock.app, follow_redirects=False)
    ambiente = {"transporte": navegador._transport}

    url = bling_oauth.url_de_autorizacao(session)
    state = parse_qs(urlparse(url).query)["state"][0]
    code = parse_qs(
        urlparse(
            navegador.post("/Api/v3/oauth/authorize/aprovar", data={"state": state}).headers[
                "location"
            ]
        ).query
    )["code"][0]
    bling_oauth.consumir_state(session, state)
    bling_oauth.trocar_code(session, code, transport=ambiente["transporte"])
    session.commit()

    def criar(sessao_erp):
        t = ambiente["transporte"]
        return BlingClient(
            lambda forcar: bling_oauth.token_valido(sessao_erp, t, forcar_refresh=forcar),
            transport=t,
            limitador=SemEspera(),
        )

    monkeypatch.setattr(worker, "criar_erp_client", criar)
    ambiente["estado"] = mock.app.state.estado
    return ambiente


def _pedidos_no_mock(estado, numero_loja):
    return [p for p in estado.pedidos.values() if p["numeroLoja"] == numero_loja]


def test_refresh_do_token_no_meio_da_tarefa_nao_libera_a_tarefa(session, bling):
    # Token quase vencido: a primeira chamada ao ERP dentro da tarefa vai renovar (e fazer commit).
    with Session(get_engine()) as s:
        s.execute(update(ErpToken).values(expires_at=datetime.now(UTC) + timedelta(minutes=1)))
        s.commit()
        refresh_antes = token_store.carregar(s, "bling-falso").refresh_token

    vista_por_outro_worker = []
    original = bling["transporte"].handle_request

    def espiar(request):
        if request.url.path.endswith("/pedidos/vendas") and request.method == "POST":
            # Já houve refresh (commit) a esta altura. Outro worker tenta pegar trabalho:
            with Session(get_engine()) as outro:
                vista_por_outro_worker.append(fila.reivindicar(outro))
        return original(request)

    bling["transporte"].handle_request = espiar
    pid = enviar_webhook(pedido_da_loja("LOJA-000101")).json()["pedido_id"]
    worker.processar_uma()

    with Session(get_engine()) as s:
        assert (
            token_store.carregar(s, "bling-falso").refresh_token != refresh_antes
        )  # renovou mesmo
        assert s.get(Pedido, pid).status == "enviado"
    # A tarefa de envio continuou reservada durante o refresh: o outro worker não a pegou
    # (pode ter pegado um recálculo de estoque, que é outra tarefa).
    assert all(v is None or v.tipo != "enviar_pedido" for v in vista_por_outro_worker)
    assert len(_pedidos_no_mock(bling["estado"], "LOJA-000101")) == 1


def test_resposta_perdida_depois_de_criar_nao_duplica_o_pedido(session, bling):
    original = bling["transporte"].handle_request
    perdidas = []

    def perder_a_primeira_resposta(request):
        resposta = original(request)  # o Bling falso PROCESSA e cria o pedido...
        if (
            request.method == "POST"
            and request.url.path.endswith("/pedidos/vendas")
            and not perdidas
        ):
            perdidas.append(resposta.status_code)
            raise httpx2.ReadTimeout(
                "resposta não chegou", request=request
            )  # ...mas a resposta some
        return resposta

    bling["transporte"].handle_request = perder_a_primeira_resposta
    pid = enviar_webhook(pedido_da_loja("LOJA-000102")).json()["pedido_id"]

    worker.processar_uma()  # 1ª tentativa: criou no ERP, mas o hub viu timeout
    assert perdidas == [201]
    assert len(_pedidos_no_mock(bling["estado"], "LOJA-000102")) == 1
    with Session(get_engine()) as s:
        assert s.get(Pedido, pid).status == "na_fila"

    vencer_esperas()
    worker.processar_uma()  # 2ª tentativa: encontra o pedido pelo número da loja

    assert len(_pedidos_no_mock(bling["estado"], "LOJA-000102")) == 1  # continua UM só
    with Session(get_engine()) as s:
        pedido = s.get(Pedido, pid)
        assert pedido.status == "enviado"
        assert pedido.erp_pedido_id == _pedidos_no_mock(bling["estado"], "LOJA-000102")[0]["id"]
    assert eventos(pid)[-1] == "enviado"
