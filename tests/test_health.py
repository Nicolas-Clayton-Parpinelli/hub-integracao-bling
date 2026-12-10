from fastapi.testclient import TestClient

from app import db
from app.config import get_settings
from app.main import app

client = TestClient(app)


def test_health_ok_quando_banco_responde():
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["database"] == "ok"


def test_health_503_quando_banco_cai(monkeypatch):
    monkeypatch.setattr("app.main.database_is_up", lambda: False)
    resp = client.get("/health")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "degraded",
        "database": "unreachable",
        "erp_backend": get_settings().erp_backend,
    }


def test_engine_aponta_para_postgres():
    assert db.get_engine().dialect.name == "postgresql"


def test_pagina_inicial_aponta_para_a_loja_e_o_painel():
    from fastapi.testclient import TestClient

    from app.main import app

    html = TestClient(app).get("/").text
    assert 'href="/loja/"' in html and 'href="/painel"' in html


def test_pagina_inicial_responde_a_head():
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).head("/").status_code == 200
