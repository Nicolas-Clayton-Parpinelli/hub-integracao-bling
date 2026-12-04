import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

import httpx2
import pytest
from sqlalchemy import update

from app.erp import bling_oauth, token_store
from app.erp.base import ErpAuthError, ErpUnavailable
from app.models import OAuthState


def _resposta_token(access="novo-acesso", refresh="novo-refresh"):
    return httpx2.Response(
        200,
        json={
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": 21600,
            "token_type": "Bearer",
        },
    )


class Gravador:
    """Transport falso que guarda as requisições e responde o que mandarmos."""

    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.requisicoes: list[httpx2.Request] = []

    def __call__(self, request):
        self.requisicoes.append(request)
        return self.respostas.pop(0)

    @property
    def transport(self):
        return httpx2.MockTransport(self)


def test_url_de_autorizacao_tem_state_salvo(session):
    url = bling_oauth.url_de_autorizacao(session)
    qs = parse_qs(urlparse(url).query)
    assert url.startswith("https://www.bling.com.br/Api/v3/oauth/authorize?")
    assert qs["response_type"] == ["code"]
    assert qs["client_id"] == ["cliente-teste"]
    assert session.get(OAuthState, qs["state"][0]) is not None


def test_state_so_vale_uma_vez(session):
    state = parse_qs(urlparse(bling_oauth.url_de_autorizacao(session)).query)["state"][0]
    assert bling_oauth.consumir_state(session, state) is True
    assert bling_oauth.consumir_state(session, state) is False


def test_state_vencido_e_recusado(session):
    state = parse_qs(urlparse(bling_oauth.url_de_autorizacao(session)).query)["state"][0]
    antigo = datetime.now(UTC) - timedelta(minutes=11)
    session.execute(update(OAuthState).values(created_at=antigo))
    assert bling_oauth.consumir_state(session, state) is False


def test_troca_do_code_usa_basic_auth_e_nao_manda_segredo_no_corpo(session):
    g = Gravador(_resposta_token())
    bling_oauth.trocar_code(session, "code-abc", transport=g.transport)

    req = g.requisicoes[0]
    esperado = base64.b64encode(b"cliente-teste:segredo-teste").decode()
    assert str(req.url) == "https://www.bling.com.br/Api/v3/oauth/token"
    assert req.headers["authorization"] == f"Basic {esperado}"
    assert req.headers["enable-jwt"] == "1"
    corpo = parse_qs(req.content.decode())
    assert corpo == {"grant_type": ["authorization_code"], "code": ["code-abc"]}
    assert token_store.carregar(session, "bling").access_token == "novo-acesso"


def test_code_recusado_vira_erro_de_autenticacao(session):
    g = Gravador(httpx2.Response(400, json={"error": "invalid_grant"}))
    with pytest.raises(ErpAuthError):
        bling_oauth.trocar_code(session, "code-velho", transport=g.transport)


def test_bling_fora_do_ar_no_token_vira_indisponivel(session):
    g = Gravador(httpx2.Response(503))
    with pytest.raises(ErpUnavailable):
        bling_oauth.trocar_code(session, "code", transport=g.transport)


def _salvar(session, minutos):
    token_store.salvar(
        session,
        "bling",
        token_store.Tokens(
            "acesso-antigo", "refresh-antigo", datetime.now(UTC) + timedelta(minutes=minutos)
        ),
    )
    session.commit()


def test_token_valido_nao_chama_o_bling_se_ainda_vale(session):
    _salvar(session, minutos=60)
    g = Gravador()
    assert bling_oauth.token_valido(session, transport=g.transport) == "acesso-antigo"
    assert g.requisicoes == []


def test_token_perto_de_vencer_e_renovado_com_o_refresh(session):
    _salvar(session, minutos=2)
    g = Gravador(_resposta_token())
    assert bling_oauth.token_valido(session, transport=g.transport) == "novo-acesso"

    corpo = parse_qs(g.requisicoes[0].content.decode())
    assert corpo == {"grant_type": ["refresh_token"], "refresh_token": ["refresh-antigo"]}
    # O Bling troca o refresh token a cada renovação: o novo precisa ser guardado.
    assert token_store.carregar(session, "bling").refresh_token == "novo-refresh"


def test_sem_conexao_pede_login(session):
    with pytest.raises(ErpAuthError, match="/bling/login"):
        bling_oauth.token_valido(session)
