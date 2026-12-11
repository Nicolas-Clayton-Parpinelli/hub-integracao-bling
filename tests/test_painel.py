"""Painel: fechado sem login, formulário só com CSRF, HTML escapado, ações funcionando e
níveis de alerta que não gritam à toa."""

import re
import time
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.main import app
from app.models import Divergencia, ErpToken, MetricaMinuto, Pedido, Tarefa
from app.painel import dados, sessao
from app.reconciliacao import servico as reconciliacao
from tests.ajuda_fila import enviar_webhook, pedido_da_loja

TOKEN = "admin-do-painel"


@pytest.fixture(autouse=True)
def token(monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_token", TOKEN)


def navegador():
    return TestClient(app, follow_redirects=False)


def logado():
    nav = navegador()
    r = nav.post("/painel/entrar", data={"token": TOKEN})
    assert r.status_code == 303
    return nav


def csrf(nav, pagina="/painel"):
    return re.search(r'name="csrf" value="([0-9a-f]+)"', nav.get(pagina).text).group(1)


# --- entrar ----------------------------------------------------------------------------


def test_sem_login_vai_para_a_tela_de_entrar(session):
    for pagina in ("/painel", "/painel/pedidos", "/painel/fila", "/painel/reconciliacao"):
        r = navegador().get(pagina)
        assert (r.status_code, r.headers["location"]) == (303, "/painel/entrar")


def test_token_errado_nao_entra(session):
    r = navegador().post("/painel/entrar", data={"token": "chute"})
    assert r.status_code == 401 and sessao.COOKIE not in r.cookies


def test_cookie_da_sessao_e_protegido(session):
    r = navegador().post("/painel/entrar", data={"token": TOKEN})
    cabecalho = r.headers["set-cookie"].lower()
    assert (
        "httponly" in cabecalho and "samesite=strict" in cabecalho and "path=/;" in cabecalho + ";"
    )
    assert TOKEN not in cabecalho


def test_sessao_vencida_ou_adulterada_nao_vale(session):
    velha = sessao.nova_sessao(agora=time.time() - sessao.DURACAO_S - 1)
    assert not sessao.sessao_valida(velha)
    boa = sessao.nova_sessao()
    expira, nonce, papel, assinatura = boa.split(".")
    assert not sessao.sessao_valida(f"{int(expira) + 999999}.{nonce}.{papel}.{assinatura}")


def test_trocar_o_token_derruba_as_sessoes(session, monkeypatch):
    nav = logado()
    assert nav.get("/painel").status_code == 200
    monkeypatch.setattr(get_settings(), "admin_token", "token-novo")
    assert nav.get("/painel").status_code == 303


def test_sem_admin_token_o_painel_fica_fechado(session, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_token", "")
    assert navegador().post("/painel/entrar", data={"token": ""}).status_code == 503


# --- páginas e escape ------------------------------------------------------------------


def test_todas_as_paginas_abrem_e_escapam_html(session):
    dados_pedido = pedido_da_loja()
    dados_pedido["cliente"]["nome"] = "<script>alert(1)</script>"
    enviar_webhook(dados_pedido)
    nav = logado()
    for pagina in (
        "/painel",
        "/painel/pedidos",
        "/painel/pedidos/1",
        "/painel/fila",
        "/painel/avisos",
        "/painel/reconciliacao",
    ):
        r = nav.get(pagina)
        assert r.status_code == 200, pagina
        assert "<script>" not in r.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in nav.get("/painel/pedidos").text


def test_aviso_na_url_e_escapado(session):
    r = logado().get("/painel?aviso=<b>oi</b>")
    assert "&lt;b&gt;oi&lt;/b&gt;" in r.text


def test_linha_do_tempo_do_pedido(session):
    enviar_webhook(pedido_da_loja())
    texto = logado().get("/painel/pedidos/1").text
    assert "Linha do tempo" in texto and "LOJA-000001" in texto


# --- ações exigem CSRF -----------------------------------------------------------------


def _matar_uma_tarefa():
    enviar_webhook(pedido_da_loja())
    with Session(get_engine()) as s:
        tid = s.query(Tarefa).filter(Tarefa.tipo == "enviar_pedido").one().id
        s.execute(update(Tarefa).where(Tarefa.id == tid).values(status="morta", tentativas=8))
        s.commit()
    return tid


def test_reprocessar_sem_csrf_e_recusado(session):
    tid = _matar_uma_tarefa()
    nav = logado()
    assert nav.post(f"/painel/fila/{tid}/reprocessar", data={}).status_code == 403
    assert nav.post(f"/painel/fila/{tid}/reprocessar", data={"csrf": "0" * 32}).status_code == 403


def test_reprocessar_com_csrf_devolve_a_fila(session):
    tid = _matar_uma_tarefa()
    nav = logado()
    r = nav.post(f"/painel/fila/{tid}/reprocessar", data={"csrf": csrf(nav)})
    assert r.status_code == 303
    with Session(get_engine()) as s:
        assert s.get(Tarefa, tid).status == "pendente"
        assert s.get(Pedido, 1).status == "na_fila"


def test_csrf_de_outra_sessao_nao_serve(session):
    tid = _matar_uma_tarefa()
    outro = csrf(logado())
    assert logado().post(f"/painel/fila/{tid}/reprocessar", data={"csrf": outro}).status_code == 403


def _pendencia():
    with Session(get_engine()) as s:
        execucao = reconciliacao.iniciar_manual(s, "teste")
        s.add(
            Divergencia(
                execucao_id=execucao.id,
                sku="TESTE-CAM-P",
                campo="estoque",
                valor_loja="11",
                valor_esperado="19",
                acao="pendente",
            )
        )
        s.commit()
        return s.query(Divergencia).one().id


def test_aprovar_pelo_painel_guarda_o_nome(session):
    did = _pendencia()
    nav = logado()
    r = nav.post(
        f"/painel/reconciliacao/{did}/aprovar", data={"csrf": csrf(nav), "nome": "Nicolas"}
    )
    assert r.status_code == 303 and "aprovada" in r.headers["location"]
    with Session(get_engine()) as s:
        d = s.get(Divergencia, did)
        assert (d.acao, d.decidido_por) == ("aprovado", "Nicolas")


def test_aprovar_sem_nome_nao_decide(session):
    did = _pendencia()
    nav = logado()
    nav.post(f"/painel/reconciliacao/{did}/aprovar", data={"csrf": csrf(nav), "nome": " "})
    with Session(get_engine()) as s:
        assert s.get(Divergencia, did).acao == "pendente"


def test_sku_pulado_nao_aparece_como_seta_vazia(session):
    """Um SKU com recálculo na fila não tem valores: antes aparecia "em andamento ( → )"."""
    with Session(get_engine()) as s:
        execucao = reconciliacao.iniciar_manual(s, "teste")
        s.add(Divergencia(execucao_id=execucao.id, sku="X", campo="estoque", acao="em_andamento"))
        s.commit()
    pagina = logado().get("/painel/reconciliacao").text
    assert "conferida depois" in pagina and "( → )" not in pagina and "(—" not in pagina


def test_saldo_do_erp_sem_casa_decimal_sobrando():
    from decimal import Decimal

    assert reconciliacao._numero(Decimal("20.0")) == "20"
    assert reconciliacao._numero(Decimal("2.50")) == "2.5"
    assert reconciliacao._numero(Decimal("0E+1")) == "0"


def test_rodar_reconciliacao_pelo_painel(session):
    nav = logado()
    r = nav.post("/painel/reconciliacao/rodar", data={"csrf": csrf(nav), "nome": "Nicolas"})
    assert "na%20fila" in r.headers["location"]


def test_caos_so_existe_com_o_bling_falso(session, monkeypatch):
    chamadas = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {}

    monkeypatch.setattr(
        "app.painel.rotas.httpx2.request",
        lambda metodo, url, **kw: chamadas.append((url, kw)) or Resp(),
    )
    nav = logado()
    monkeypatch.setattr(get_settings(), "erp_backend", "real")
    assert nav.post("/painel/caos/limite", data={"csrf": csrf(nav)}).status_code == 404
    assert "Teste de caos" not in nav.get("/painel").text
    monkeypatch.setattr(get_settings(), "erp_backend", "mock")
    assert nav.post("/painel/caos/limite", data={"csrf": csrf(nav)}).status_code == 303
    posts = [c for c in chamadas if c[1].get("json")]  # o GET /_caos da tela não conta
    assert posts[0][0].endswith("/_caos") and posts[0][1]["json"] == {"taxa_429": 0.5}
    assert posts[0][1]["headers"]["X-Admin-Token"] == get_settings().mock_bling_admin_token


def test_sair_apaga_o_cookie(session):
    nav = logado()
    nav.post("/painel/sair", data={"csrf": csrf(nav)})
    assert nav.get("/painel").status_code == 303


# --- níveis: alarme só quando é problema ---------------------------------------------


AGORA = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def _tarefa(s, **campos):
    s.add(Tarefa(tipo="recalcular_estoque", chave=f"k{campos.pop('n')}", **campos))


def test_fila_separa_espera_normal_de_atraso(session):
    with Session(get_engine()) as s:
        _tarefa(
            s, n=1, status="pendente", tentativas=2, proxima_execucao=AGORA + timedelta(seconds=30)
        )
        _tarefa(s, n=2, status="pendente", proxima_execucao=AGORA - timedelta(seconds=10))
        s.commit()
        f = dados.fila(s, AGORA)
        assert (f["esperando_nova_tentativa"], f["prontas"], f["atrasadas"], f["nivel"]) == (
            1,
            1,
            0,
            "ok",
        )
        _tarefa(s, n=3, status="pendente", proxima_execucao=AGORA - timedelta(minutes=5))
        s.commit()
        f = dados.fila(s, AGORA)
        assert (f["atrasadas"], f["nivel"], f["mais_antiga_pronta_ha_s"]) == (1, "problema", 300)


def test_login_do_bling_avisa_antes_de_vencer(session):
    with Session(get_engine()) as s:
        assert dados.conexao_erp(s, AGORA)["nivel"] == "problema"  # sem conexão
        for dias, nivel in ((1, "ok"), (21, "atencao"), (28, "problema")):
            s.merge(
                ErpToken(
                    provider="bling",
                    access_token_enc="x",
                    refresh_token_enc="y",
                    expires_at=AGORA,
                    updated_at=AGORA - timedelta(days=dias),
                )
            )
            s.commit()
            c = dados.conexao_erp(s, AGORA)
            assert (c["nivel"], c["login_dias_restantes"]) == (nivel, 30 - dias), dias


def _metrica(s, endpoint, status, qtd, faixa="ate_100ms", origem="bling"):
    s.merge(
        MetricaMinuto(
            minuto=AGORA - timedelta(minutes=1),
            origem=origem,
            endpoint=endpoint,
            status=status,
            qtd=qtd,
            soma_ms=50.0 * qtd,
            max_ms=90,
            **{c: (qtd if c == faixa else 0) for c in dados.COLUNAS_FAIXA},
        )
    )


def test_endpoints_separam_429_de_falha_e_calculam_p95(session):
    with Session(get_engine()) as s:
        _metrica(s, "GET /produtos", 200, 90)
        _metrica(s, "GET /produtos", 429, 10, faixa="ate_50ms")
        _metrica(s, "POST /pedidos/vendas", 200, 90, faixa="ate_250ms")
        _metrica(s, "POST /pedidos/vendas", 500, 6, faixa="ate_5000ms")
        _metrica(s, "POST /pedidos/vendas", 0, 4, faixa="acima")
        s.commit()
        linhas = {e["endpoint"]: e for e in dados.endpoints(s, AGORA)}
    produtos, pedidos = linhas["GET /produtos"], linhas["POST /pedidos/vendas"]
    assert (produtos["limite_429"], produtos["taxa_falha"], produtos["nivel"]) == (10, 0, "atencao")
    assert (pedidos["erro_5xx"], pedidos["sem_resposta"], pedidos["taxa_falha"]) == (6, 4, 10.0)
    assert pedidos["nivel"] == "problema"
    assert produtos["p95"] == "≤ 100 ms" and pedidos["p95"] == "≤ 5000 ms"


def test_metrica_velha_sai_da_janela(session):
    with Session(get_engine()) as s:
        s.add(
            MetricaMinuto(
                minuto=AGORA - timedelta(hours=2),
                origem="bling",
                endpoint="GET /x",
                status=500,
                qtd=5,
                soma_ms=1,
                max_ms=1,
                **dict.fromkeys(dados.COLUNAS_FAIXA, 0),
            )
        )
        s.commit()
        assert dados.endpoints(s, AGORA) == []


# --- /saude ----------------------------------------------------------------------------


def test_saude_nao_mostra_cliente_e_da_503_com_problema(session):
    enviar_webhook(pedido_da_loja())
    r = navegador().get("/saude")
    assert r.status_code == 503  # sem conexão com o Bling: problema
    assert "Ana" not in r.text and r.json()["erp"]["conectado"] is False


def test_uma_falha_em_poucas_chamadas_e_atencao_nao_problema(session):
    """Visto no PC: a loja reiniciou no rebuild, 1 falha em 2 chamadas virou 50% e 'Problema'."""
    with Session(get_engine()) as s:
        _metrica(s, "GET /api/produtos", 200, 1, origem="loja")
        _metrica(s, "GET /api/produtos", 0, 1, origem="loja", faixa="acima")
        s.commit()
        (linha,) = dados.endpoints(s, AGORA)
    assert (linha["taxa_falha"], linha["nivel"]) == (50.0, "atencao")


def test_cor_da_falha_vem_com_o_motivo_e_virgula(session):
    with Session(get_engine()) as s:
        _metrica(s, "POST /pedidos/vendas", 200, 2)
        _metrica(s, "POST /pedidos/vendas", 429, 1, faixa="ate_50ms")
        s.commit()
        (linha,) = dados.endpoints(s, AGORA)
    assert (linha["nivel"], linha["taxa_falha_texto"]) == ("atencao", "0,0%")
    assert "429" in linha["motivo"]
    with Session(get_engine()) as s:  # agora, para cair na janela da página
        agora = datetime.now(UTC).replace(second=0, microsecond=0)
        s.add(
            MetricaMinuto(
                minuto=agora,
                origem="bling",
                endpoint="POST /pedidos/vendas",
                status=429,
                qtd=1,
                soma_ms=3,
                max_ms=3,
                **{c: (1 if c == "ate_50ms" else 0) for c in dados.COLUNAS_FAIXA},
            )
        )
        s.commit()
    texto = logado().get("/painel").text
    assert "0,0% · 429" in texto and 'title="1 resposta(s) 429' in texto


# --- visitante (etapa 10, juiz de produto) --------------------------------------------


@pytest.fixture
def visitante_liberado(monkeypatch):
    monkeypatch.setattr(get_settings(), "painel_visitante", True)


def visitante():
    nav = navegador()
    assert nav.post("/painel/entrar-visitante").status_code == 303
    return nav


def _modo_demo(monkeypatch, ligado=True):
    monkeypatch.setattr(get_settings(), "erp_backend", "mock" if ligado else "real")
    monkeypatch.setattr(get_settings(), "demo_recomecar_ao_subir", ligado)


def test_visitante_desligado_por_padrao(session):
    assert navegador().post("/painel/entrar-visitante").status_code == 404
    assert "Entrar como visitante" not in navegador().get("/painel/entrar").text


def test_visitante_ve_nomes_mascarados(session, visitante_liberado):
    enviar_webhook(pedido_da_loja())  # cliente "Ana Souza"
    nav = visitante()
    assert (
        "Ana S." in nav.get("/painel/pedidos").text
        and "Souza" not in nav.get("/painel/pedidos").text
    )
    assert "Souza" not in nav.get("/painel/pedidos/1").text
    assert "Ana Souza" in logado().get("/painel/pedidos").text


def test_visitante_nao_vira_admin_editando_o_cookie(session, visitante_liberado):
    nav = visitante()
    valor = nav.cookies.get(sessao.COOKIE)
    assert sessao.sessao_valida(valor) == "visitante"
    expira, nonce, _, assinatura = valor.split(".")
    assert sessao.sessao_valida(f"{expira}.{nonce}.admin.{assinatura}") is None


def test_visitante_so_olha_com_o_bling_real(session, visitante_liberado, monkeypatch):
    _modo_demo(monkeypatch, ligado=False)
    tid = _matar_uma_tarefa()
    nav = visitante()
    assert '<button class="botao">Reprocessar</button>' not in nav.get("/painel/fila").text
    r = nav.post(f"/painel/fila/{tid}/reprocessar", data={"csrf": csrf(nav)})
    assert r.status_code == 403


def test_visitante_age_na_demo_e_fica_registrado_como_visitante(
    session, visitante_liberado, monkeypatch
):
    _modo_demo(monkeypatch)
    did = _pendencia()
    nav = visitante()
    nav.post(
        f"/painel/reconciliacao/{did}/aprovar", data={"csrf": csrf(nav), "nome": "Recrutadora"}
    )
    with Session(get_engine()) as s:
        assert s.get(Divergencia, did).decidido_por == "Recrutadora (visitante)"


def test_visitante_nao_conecta_o_bling(session, visitante_liberado):
    r = visitante().get("/bling/login")
    assert r.status_code == 303 and "/painel/entrar" in r.headers["location"]


def test_botoes_de_demonstracao(session, monkeypatch):
    from app.loja.models import LojaProduto
    from app.loja.servico import semear_catalogo
    from app.painel import rotas

    _modo_demo(monkeypatch)
    chamadas = []
    monkeypatch.setattr(
        rotas,
        "_bling_falso",
        lambda m, r, json=None, timeout=5: chamadas.append((m, r, json)) or {},
    )
    with Session(get_engine()) as s:
        semear_catalogo(s)
        s.commit()
    nav = logado()
    r = nav.post("/painel/demo/aviso-repetido", data={"csrf": csrf(nav)})
    assert r.headers["location"].startswith("/painel/avisos")
    assert ("POST", "/_demo/aviso-repetido", {"codigo": "TESTE-CANECA", "vezes": 50}) in chamadas
    r = nav.post("/painel/demo/estoque-por-fora", data={"csrf": csrf(nav)})
    assert r.headers["location"].startswith("/painel/reconciliacao")
    with Session(get_engine()) as s:
        caneca = s.query(LojaProduto).filter(LojaProduto.sku == "TESTE-CANECA").one()
        assert caneca.estoque == 25 + 15


def test_painel_mostra_qual_caos_esta_ligado(session, monkeypatch):
    from app.painel import rotas

    _modo_demo(monkeypatch)
    monkeypatch.setattr(
        rotas,
        "_bling_falso",
        lambda m, r, json=None, timeout=5: {"taxa_429": 0.5, "taxa_500": 0, "latencia_ms": 0},
    )
    assert "metade das chamadas recebe limite (429)" in logado().get("/painel").text
