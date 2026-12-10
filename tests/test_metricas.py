"""Métricas: somam certo entre descargas, separam 429 de 5xx e de "sem resposta", e nunca
contam o painel nem a espera do limitador."""

import time

import httpx2
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import metricas
from app.db import get_engine
from app.erp.base import ErpRateLimited, ErpUnavailable
from app.erp.bling_client import BlingClient, LimitadorDeTaxa
from app.models import MetricaMinuto
from tests.ajuda_fila import client


@pytest.fixture(autouse=True)
def coletor_limpo(monkeypatch):
    novo = metricas.Coletor()
    monkeypatch.setattr(metricas, "COLETOR", novo)
    return novo


def linhas(**filtro):
    with Session(get_engine()) as s:
        q = select(MetricaMinuto)
        for campo, valor in filtro.items():
            q = q.where(getattr(MetricaMinuto, campo) == valor)
        return list(s.scalars(q))


def test_normaliza_ids_no_caminho():
    assert metricas.normalizar_caminho("/pedidos/vendas/123/situacoes/9?x=1") == (
        "/pedidos/vendas/{id}/situacoes/{id}"
    )
    assert metricas.normalizar_caminho("/produtos/TESTE-1") == "/produtos/TESTE-1"


def test_descargas_somam_no_mesmo_balde(session, coletor_limpo):
    coletor_limpo.registrar("bling", "GET /produtos", 200, 40)
    coletor_limpo.registrar("bling", "GET /produtos", 200, 300)
    assert coletor_limpo.descarregar() == 1
    coletor_limpo.registrar("bling", "GET /produtos", 200, 7000)
    coletor_limpo.descarregar()  # outra descarga (ou outro processo) no mesmo minuto
    (linha,) = linhas(origem="bling")
    assert linha.qtd == 3 and linha.max_ms == 7000
    assert (linha.ate_50ms, linha.ate_500ms, linha.acima) == (1, 1, 1)


def test_falha_ao_gravar_devolve_ao_buffer(session, coletor_limpo, monkeypatch):
    coletor_limpo.registrar("loja", "GET /api/produtos", 200, 10)
    monkeypatch.setattr(metricas, "get_engine", lambda: (_ for _ in ()).throw(RuntimeError("db")))
    assert coletor_limpo.descarregar() == 0
    monkeypatch.undo()
    monkeypatch.setattr(metricas, "COLETOR", coletor_limpo)
    assert coletor_limpo.descarregar() == 1
    assert linhas(origem="loja")[0].qtd == 1


def test_buffer_tem_teto(coletor_limpo, monkeypatch):
    monkeypatch.setattr(metricas, "MAX_CHAVES", 2)
    for i in range(5):
        coletor_limpo.registrar("api", f"GET /r{i}", 200, 1)
    assert coletor_limpo.descartadas == 3


def test_api_rotula_pelo_modelo_da_rota_e_ignora_painel_e_health(session, coletor_limpo):
    client.get("/pedidos/12345", headers={"X-Admin-Token": "admin-teste"})
    client.get("/pedidos/999", headers={"X-Admin-Token": "admin-teste"})
    client.get("/health")
    client.get("/painel")
    coletor_limpo.descarregar()
    endpoints = {(m.endpoint, m.status): m.qtd for m in linhas(origem="api")}
    assert endpoints == {("GET /pedidos/{pedido_id}", 404): 2}


class SemEspera(LimitadorDeTaxa):
    def aguardar(self):
        pass


class Lento(LimitadorDeTaxa):
    def aguardar(self):
        time.sleep(0.3)  # espera do próprio hub: não é culpa do ERP


def _bling(handler, limitador=None):
    return BlingClient(
        lambda forcar: "t",
        transport=httpx2.MockTransport(handler),
        limitador=limitador or SemEspera(),
    )


def test_erp_separa_429_500_e_sem_resposta(session, coletor_limpo):
    respostas = iter([httpx2.Response(429), httpx2.Response(500)])
    c = _bling(lambda req: next(respostas))
    for _ in range(2):
        with pytest.raises((ErpRateLimited, ErpUnavailable)):
            c.listar_produtos()

    def cai(req):
        raise httpx2.ConnectTimeout("x", request=req)

    with pytest.raises(ErpUnavailable):
        _bling(cai).obter_produto(42)
    coletor_limpo.descarregar()
    vistos = {(m.endpoint, m.status) for m in linhas(origem="bling")}
    assert vistos == {("GET /produtos", 429), ("GET /produtos", 500), ("GET /produtos/{id}", 0)}


def test_tempo_do_erp_nao_inclui_a_espera_do_limitador(session, coletor_limpo):
    _bling(lambda req: httpx2.Response(200, json={"data": []}), Lento()).listar_produtos()
    coletor_limpo.descarregar()
    (linha,) = linhas(origem="bling")
    assert linha.max_ms < 250


def test_401_que_renova_conta_duas_chamadas(session, coletor_limpo):
    respostas = iter([httpx2.Response(401), httpx2.Response(200, json={"data": []})])
    _bling(lambda req: next(respostas)).listar_produtos()
    coletor_limpo.descarregar()
    with Session(get_engine()) as s:
        assert s.scalar(select(func.sum(MetricaMinuto.qtd))) == 2


def test_registrar_nunca_levanta(coletor_limpo):
    coletor_limpo.registrar("api", None, "não é número", 1)  # entrada absurda: só loga
