from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from app.config import get_settings
from app.erp import bling_oauth, token_store
from app.main import app

client = TestClient(app, follow_redirects=False)


def logado() -> TestClient:
    """Navegador com sessão do painel: só assim /bling/login começa a conexão."""
    nav = TestClient(app, follow_redirects=False)
    assert nav.post("/painel/entrar", data={"token": "admin-teste"}).status_code == 303
    return nav


def test_login_sem_sessao_do_painel_vai_para_entrar(session):
    resp = client.get("/bling/login")
    assert (resp.status_code, resp.headers["location"]) == (303, "/painel/entrar?motivo=bling")


def test_callback_de_outro_navegador_e_recusado(session):
    """Login-CSRF: o state é válido, mas foi outro navegador que começou a conexão."""
    nav = logado()
    state = parse_qs(urlparse(nav.get("/bling/login").headers["location"]).query)["state"][0]
    resp = client.get("/bling/callback", params={"code": "c", "state": state})
    assert resp.status_code == 400 and "navegador" in resp.json()["detail"]


def test_login_redireciona_para_o_bling(session):
    resp = logado().get("/bling/login")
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
    nav = logado()
    state = parse_qs(urlparse(nav.get("/bling/login").headers["location"]).query)["state"][0]

    resp = nav.get("/bling/callback", params={"code": "c", "state": state})
    assert resp.status_code == 200
    status = client.get("/bling/status", headers={"X-Admin-Token": "admin-teste"}).json()
    assert status["conectado"] is True
    assert "a" not in status.values()  # o token nunca aparece


def test_status_sem_conexao(session):
    assert client.get("/bling/status", headers={"X-Admin-Token": "admin-teste"}).json() == {
        "conectado": False,
        "pedidos_aguardando_login": 0,
    }


def test_login_sem_chave_de_criptografia_falha_antes_de_ir_ao_bling(session, monkeypatch):
    nav = logado()
    monkeypatch.setattr(get_settings(), "token_encryption_key", "")
    resp = nav.get("/bling/login")
    assert resp.status_code == 500
    assert "TOKEN_ENCRYPTION_KEY" in resp.json()["detail"]


def test_login_com_chave_invalida_explica_o_problema(session, monkeypatch):
    nav = logado()
    monkeypatch.setattr(get_settings(), "token_encryption_key", "isto-nao-e-uma-chave")
    resp = nav.get("/bling/login")
    assert resp.status_code == 500
    assert "inválida" in resp.json()["detail"]


def test_login_sem_client_id_falha_antes_de_ir_ao_bling(session, monkeypatch):
    nav = logado()
    monkeypatch.setattr(get_settings(), "bling_client_id", "")
    assert nav.get("/bling/login").status_code == 500
