from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.erp import bling_oauth, token_store
from app.main import app

client = TestClient(app, follow_redirects=False)


def test_login_redireciona_para_o_bling(session):
    resp = client.get("/bling/login")
    assert resp.status_code == 302
    assert resp.headers["location"].startswith("https://www.bling.com.br/Api/v3/oauth/authorize")


def test_callback_com_state_falso_e_recusado(session):
    resp = client.get("/bling/callback", params={"code": "x", "state": "inventado"})
    assert resp.status_code == 400


def test_callback_completo_conecta(session, monkeypatch):
    def troca_falsa(sess, code, transport=None):
        t = token_store.Tokens("a", "r", datetime.now(UTC) + timedelta(hours=6))
        token_store.salvar(sess, bling_oauth.provider(), t)
        return t

    monkeypatch.setattr(bling_oauth, "trocar_code", troca_falsa)
    state = parse_qs(urlparse(client.get("/bling/login").headers["location"]).query)["state"][0]

    resp = client.get("/bling/callback", params={"code": "c", "state": state})
    assert resp.status_code == 200
    status = client.get("/bling/status").json()
    assert status["conectado"] is True
    assert "a" not in status.values()  # o token nunca aparece


def test_status_sem_conexao(session):
    assert client.get("/bling/status").json() == {"conectado": False}
