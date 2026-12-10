"""Deploy de serviço único: a loja e o Bling falso funcionam montados em /loja e /bling-falso,
a assinatura hub->loja continua valendo, e a subida recusa configuração insegura."""

import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import tudo_em_um
from app.config import Settings, get_settings
from app.db import get_engine
from app.erp import token_store
from app.loja.servico import semear_catalogo
from app.mock_bling import main as bling_falso
from app.models import ErpToken, Pedido
from app.pedidos.assinatura import assinar
from tests.ajuda_fila import client, enviar_webhook, pedido_da_loja

servico = TestClient(tudo_em_um.app, follow_redirects=False)


@pytest.fixture
def catalogo(session):
    with Session(get_engine()) as s:
        semear_catalogo(s)
        s.commit()


def test_loja_montada_usa_o_prefixo_nos_links(catalogo):
    html = servico.get("/loja/").text
    assert 'action="/loja/checkout"' in html and 'href="/loja/"' in html
    r = servico.post("/loja/checkout", data={"qtd_TESTE-CANECA": "1", "nome": "Ana"})
    assert r.status_code == 303 and r.headers["location"].startswith("/loja/pedidos/")


def _assinado(rota):
    cab = assinar(
        get_settings().loja_webhook_secret, b"", contexto=f"hub->loja GET {rota}", prefixo="X-Hub"
    )
    return servico.get("/loja" + rota, headers=cab)


def test_assinatura_do_hub_vale_com_a_loja_montada(catalogo):
    assert _assinado("/api/produtos").status_code == 200
    # Quem assina a rota com o prefixo não passa: o contexto é a rota de dentro da loja.
    cab = assinar(
        get_settings().loja_webhook_secret,
        b"",
        contexto="hub->loja GET /loja/api/produtos",
        prefixo="X-Hub",
    )
    assert servico.get("/loja/api/produtos", headers=cab).status_code == 401


def test_tela_de_autorizar_do_bling_falso_escapa_o_state_e_usa_o_prefixo(monkeypatch):
    monkeypatch.setattr(get_settings(), "erp_backend", "mock")
    r = servico.get(
        "/bling-falso/Api/v3/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": bling_falso.CLIENT_ID,
            "state": '"><script>x</script>',
        },
    )
    assert "<script>x</script>" not in r.text and "&lt;script&gt;" in r.text
    assert 'action="/bling-falso/Api/v3/oauth/authorize/aprovar"' in r.text


def test_botoes_do_bling_falso_exigem_token_quando_publicado(monkeypatch):
    monkeypatch.setattr(get_settings(), "erp_backend", "mock")
    monkeypatch.setattr(bling_falso, "ADMIN_TOKEN", "t" * 40)
    assert servico.post("/bling-falso/_caos", json={}).status_code == 401
    assert servico.post("/bling-falso/_reset").status_code == 401
    ok = servico.post("/bling-falso/_caos", json={}, headers={"X-Admin-Token": "t" * 40})
    assert ok.status_code == 200


def test_json_de_pedidos_exige_token(session):
    enviar_webhook(pedido_da_loja())
    assert client.get("/pedidos").status_code == 401
    assert client.get("/pedidos/1").status_code == 401
    assert client.get("/pedidos", headers={"X-Admin-Token": "admin-teste"}).status_code == 200


# --- configuração de produção ---------------------------------------------------------


def _producao(**extra):
    base = dict(
        ambiente="producao",
        admin_token="a" * 64,
        token_encryption_key="chave",
        loja_webhook_secret="s" * 64,
        painel_cookie_seguro=True,
        database_url="postgresql://u:p@aws-0-sa-east-1.pooler.supabase.com:5432/postgres",
        erp_backend="mock",
        mock_bling_client_secret="m" * 40,
        mock_bling_admin_token="b" * 40,
    )
    base.update(extra)
    return Settings(_env_file=None, **base)


def test_configuracao_forte_passa():
    assert _producao().problemas_de_producao() == []


@pytest.mark.parametrize(
    ("campo", "valor", "trecho"),
    [
        ("admin_token", "curto", "ADMIN_TOKEN"),
        ("painel_cookie_seguro", False, "PAINEL_COOKIE_SEGURO"),
        ("mock_bling_client_secret", "segredo-local", "MOCK_BLING_CLIENT_SECRET"),
        ("mock_bling_admin_token", "", "MOCK_BLING_ADMIN_TOKEN"),
        ("database_url", "postgresql+psycopg://hub:hub@localhost:5432/hub", "DATABASE_URL"),
        ("loja_webhook_secret", "curto", "LOJA_WEBHOOK_SECRET"),
    ],
)
def test_configuracao_fraca_e_recusada(campo, valor, trecho, monkeypatch):
    fraca = _producao(**{campo: valor})
    assert any(trecho in p for p in fraca.problemas_de_producao())
    monkeypatch.setattr(tudo_em_um, "get_settings", lambda: fraca)
    with pytest.raises(RuntimeError, match=trecho):
        tudo_em_um.conferir_producao()


def test_url_do_supabase_ganha_o_driver():
    s = _producao(database_url="postgres://u:p@host:5432/postgres")
    assert s.database_url == "postgresql+psycopg://u:p@host:5432/postgres"


# --- recomeço da demonstração ------------------------------------------------------------


def test_demo_recomeca_e_conecta_ao_bling_falso(session, monkeypatch):
    enviar_webhook(pedido_da_loja())
    monkeypatch.setattr(get_settings(), "erp_backend", "mock")
    monkeypatch.setattr(get_settings(), "demo_recomecar_ao_subir", True)
    tudo_em_um.recomecar_demo()
    with Session(get_engine()) as s:
        assert s.scalar(select(func.count()).select_from(Pedido)) == 0
        tokens = token_store.carregar(s, "bling-falso")
    assert bling_falso.app.state.estado.token_valido(tokens.access_token)


def test_demo_nunca_recomeca_com_o_bling_real(session, monkeypatch):
    enviar_webhook(pedido_da_loja())
    monkeypatch.setattr(get_settings(), "erp_backend", "real")
    monkeypatch.setattr(get_settings(), "demo_recomecar_ao_subir", True)
    tudo_em_um.recomecar_demo()
    with Session(get_engine()) as s:
        assert s.scalar(select(func.count()).select_from(Pedido)) == 1
        assert s.get(ErpToken, "bling") is None


def test_servico_sobe_e_desce_com_o_worker(session, monkeypatch):
    monkeypatch.setattr(get_settings(), "reconciliacao_hora", -1)
    with TestClient(tudo_em_um.app) as c:
        assert c.get("/health").status_code == 200
        assert c.get("/loja/health").json()["servico"] == "loja"
        assert "worker" in {t.name for t in threading.enumerate()}
    assert "worker" not in {t.name for t in threading.enumerate()}


def test_compra_no_servico_unico_chega_ao_hub_sem_travar(catalogo, monkeypatch):
    """Visto no Render: o checkout era async e chamava o hub bloqueando o laço de eventos. Com
    loja e hub no mesmo processo, a loja esperava um hub que não conseguia responder."""
    import socket
    import time

    import httpx2
    import uvicorn

    from app.loja.models import LojaPedido

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        porta = sock.getsockname()[1]
    monkeypatch.setattr(
        get_settings(), "hub_webhook_url", f"http://127.0.0.1:{porta}/webhooks/loja/pedidos"
    )
    servidor = uvicorn.Server(
        uvicorn.Config(
            tudo_em_um.app, host="127.0.0.1", port=porta, lifespan="off", log_level="warning"
        )
    )
    fio = threading.Thread(target=servidor.run, daemon=True)
    fio.start()
    try:
        for _ in range(50):
            if servidor.started:
                break
            time.sleep(0.1)
        r = httpx2.post(
            f"http://127.0.0.1:{porta}/loja/checkout",
            data={"qtd_TESTE-CANECA": "1", "nome": "Ana"},
            timeout=8,
        )
        assert r.status_code == 303
        with Session(get_engine()) as s:
            assert s.scalars(select(LojaPedido)).one().envio_hub == "enviado"
    finally:
        servidor.should_exit = True
        fio.join(timeout=10)


def test_bling_falso_some_quando_o_hub_usa_o_bling_real(monkeypatch):
    monkeypatch.setattr(get_settings(), "erp_backend", "real")
    assert servico.get("/bling-falso/_caos").status_code == 404


def test_botoes_do_bling_falso_fecham_sem_token_em_producao(monkeypatch):
    monkeypatch.setattr(get_settings(), "erp_backend", "mock")
    monkeypatch.setattr(get_settings(), "ambiente", "producao")
    monkeypatch.setattr(bling_falso, "ADMIN_TOKEN", "")
    assert servico.delete("/bling-falso/_caos").status_code == 401
    assert servico.get("/bling-falso/_webhooks").status_code == 401
