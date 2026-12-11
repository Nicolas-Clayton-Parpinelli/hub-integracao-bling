import base64
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.mock_bling import main as mock
from app.mock_bling.estado import Estado

BASIC = "Basic " + base64.b64encode(b"hub-local:segredo-local").decode()


@pytest.fixture
def bling():
    mock.app.state.estado = Estado(semente=42)
    return TestClient(mock.app, follow_redirects=False)


def _code(bling) -> str:
    tela = bling.get(
        "/Api/v3/oauth/authorize",
        params={"response_type": "code", "client_id": "hub-local", "state": "s1"},
    )
    assert tela.status_code == 200 and "Autorizar" in tela.text
    resp = bling.post("/Api/v3/oauth/authorize/aprovar", data={"state": "s1"})
    destino = urlparse(resp.headers["location"])
    assert destino.path == "/bling/callback"
    qs = parse_qs(destino.query)
    assert qs["state"] == ["s1"]
    return qs["code"][0]


def _tokens(bling) -> dict:
    resp = bling.post(
        "/Api/v3/oauth/token",
        data={"grant_type": "authorization_code", "code": _code(bling)},
        headers={"Authorization": BASIC},
    )
    assert resp.status_code == 200
    return resp.json()


def _auth(bling) -> dict:
    return {"Authorization": f"Bearer {_tokens(bling)['access_token']}"}


# --- OAuth2 -----------------------------------------------------------------------


def test_fluxo_oauth_completo_devolve_tokens_no_formato_do_bling(bling):
    t = _tokens(bling)
    assert set(t) >= {"access_token", "refresh_token", "expires_in", "token_type"}
    assert t["token_type"] == "Bearer"


def test_code_so_vale_uma_vez(bling):
    code = _code(bling)
    dados = {"grant_type": "authorization_code", "code": code}
    assert (
        bling.post("/Api/v3/oauth/token", data=dados, headers={"Authorization": BASIC}).status_code
        == 200
    )
    segunda = bling.post("/Api/v3/oauth/token", data=dados, headers={"Authorization": BASIC})
    assert segunda.status_code == 400
    assert segunda.json()["error"]["type"] == "invalid_grant"


def test_code_vence_em_30_segundos(bling):
    est = mock.app.state.estado
    agora = [1000.0]
    est.relogio = lambda: agora[0]
    code = _code(bling)
    agora[0] += 31
    resp = bling.post(
        "/Api/v3/oauth/token",
        data={"grant_type": "authorization_code", "code": code},
        headers={"Authorization": BASIC},
    )
    assert resp.status_code == 400


def test_credenciais_no_corpo_sao_recusadas(bling):
    resp = bling.post(
        "/Api/v3/oauth/token",
        data={"grant_type": "authorization_code", "code": _code(bling), "client_secret": "x"},
        headers={"Authorization": BASIC},
    )
    assert resp.status_code == 400


def test_basic_errado_e_recusado(bling):
    errado = "Basic " + base64.b64encode(b"hub-local:outro").decode()
    resp = bling.post(
        "/Api/v3/oauth/token",
        data={"grant_type": "authorization_code", "code": _code(bling)},
        headers={"Authorization": errado},
    )
    assert resp.status_code == 401


def test_refresh_troca_o_refresh_token(bling):
    t = _tokens(bling)
    dados = {"grant_type": "refresh_token", "refresh_token": t["refresh_token"]}
    novo = bling.post("/Api/v3/oauth/token", data=dados, headers={"Authorization": BASIC})
    assert novo.status_code == 200
    assert novo.json()["refresh_token"] != t["refresh_token"]
    # o refresh antigo não vale mais
    assert (
        bling.post("/Api/v3/oauth/token", data=dados, headers={"Authorization": BASIC}).status_code
        == 400
    )


def test_api_sem_token_da_401_no_formato_do_bling(bling):
    resp = bling.get("/Api/v3/produtos")
    assert resp.status_code == 401
    assert resp.json()["error"]["type"] == "invalid_token"


def test_access_token_vencido_da_401(bling):
    est = mock.app.state.estado
    agora = [1000.0]
    est.relogio = lambda: agora[0]
    h = _auth(bling)
    agora[0] += est.access_validade_s + 1
    assert bling.get("/Api/v3/depositos", headers=h).status_code == 401


# --- recursos ---------------------------------------------------------------------


def test_produtos_paginados(bling):
    h = _auth(bling)
    todos = bling.get("/Api/v3/produtos", headers=h).json()["data"]
    mock.app.state.estado.janelas.clear()
    pag2 = bling.get("/Api/v3/produtos", params={"pagina": 2, "limite": 2}, headers=h).json()[
        "data"
    ]
    assert len(todos) == 3
    assert pag2 == todos[2:]


def test_produto_inexistente_da_404_no_formato_do_bling(bling):
    resp = bling.get("/Api/v3/produtos/1", headers=_auth(bling))
    assert resp.status_code == 404
    assert resp.json()["error"]["type"] == "RESOURCE_NOT_FOUND"


def test_criar_produto_e_codigo_duplicado(bling):
    h = _auth(bling)
    ok = bling.post(
        "/Api/v3/produtos", json={"nome": "Meia", "codigo": "MEIA-1", "preco": 15}, headers=h
    )
    assert ok.status_code == 201 and ok.json()["data"]["id"]
    mock.app.state.estado.janelas.clear()
    dup = bling.post("/Api/v3/produtos", json={"nome": "Meia 2", "codigo": "MEIA-1"}, headers=h)
    assert dup.status_code == 400
    assert dup.json()["error"]["fields"][0]["element"] == "codigo"


def _primeiro_produto(est: Estado) -> int:
    return sorted(est.produtos)[0]


def test_saldos_e_lancamento_de_estoque(bling):
    est = mock.app.state.estado
    h = _auth(bling)
    pid, dep = _primeiro_produto(est), est.deposito_padrao

    antes = bling.get("/Api/v3/estoques/saldos", params=[("idsProdutos[]", pid)], headers=h).json()[
        "data"
    ][0]
    assert antes["saldoFisicoTotal"] == 12

    for op, qtd, esperado in [("E", 3, 15), ("S", 5, 10), ("B", 7, 7)]:
        est.janelas.clear()
        r = bling.post(
            "/Api/v3/estoques",
            json={
                "produto": {"id": pid},
                "deposito": {"id": dep},
                "operacao": op,
                "quantidade": qtd,
            },
            headers=h,
        )
        assert r.status_code == 201
        assert est.saldo_total(pid) == esperado


def _criar_pedido(bling, h, est, qtd=2):
    pid = _primeiro_produto(est)
    resp = bling.post(
        "/Api/v3/pedidos/vendas",
        json={
            "contato": {"id": next(iter(est.contatos))},
            "numeroLoja": "LOJA-1",
            "itens": [{"produto": {"id": pid}, "quantidade": qtd, "valor": 49.9}],
        },
        headers=h,
    )
    assert resp.status_code == 201
    return pid, resp.json()["data"]["id"]


def test_pedido_em_aberto_nao_baixa_estoque_como_no_bling_real(bling):
    est = mock.app.state.estado
    h = _auth(bling)
    produto, pedido_id = _criar_pedido(bling, h, est)
    assert est.saldo_total(produto) == 12  # igual à conta real de teste
    pedido = est.pedidos[pedido_id]
    assert pedido["total"] == pytest.approx(99.8) and pedido["numeroLoja"] == "LOJA-1"


def test_atendido_lanca_estoque_e_cancelado_devolve(bling):
    est = mock.app.state.estado
    h = _auth(bling)
    produto, pedido_id = _criar_pedido(bling, h, est)

    est.janelas.clear()
    assert (
        bling.patch(f"/Api/v3/pedidos/vendas/{pedido_id}/situacoes/9", headers=h).status_code == 204
    )
    assert est.saldo_total(produto) == 10
    est.janelas.clear()
    bling.patch(
        f"/Api/v3/pedidos/vendas/{pedido_id}/situacoes/9", headers=h
    )  # de novo: não baixa 2x
    assert est.saldo_total(produto) == 10

    est.janelas.clear()
    bling.patch(f"/Api/v3/pedidos/vendas/{pedido_id}/situacoes/12", headers=h)
    assert est.saldo_total(produto) == 12
    assert est.pedidos[pedido_id]["situacao"]["id"] == 12


def test_situacao_inexistente_e_pedido_inexistente(bling):
    est = mock.app.state.estado
    h = _auth(bling)
    _, pedido_id = _criar_pedido(bling, h, est)
    est.janelas.clear()
    assert (
        bling.patch(f"/Api/v3/pedidos/vendas/{pedido_id}/situacoes/77", headers=h).status_code
        == 400
    )
    est.janelas.clear()
    assert bling.patch("/Api/v3/pedidos/vendas/1/situacoes/9", headers=h).status_code == 404


def test_modo_em_que_o_pedido_ja_baixa_estoque():
    est = Estado(semente=1, pedido_baixa_estoque=True)
    produto = sorted(est.produtos)[0]
    est.criar_pedido(
        {
            "contato": {"id": next(iter(est.contatos))},
            "itens": [{"produto": {"id": produto}, "quantidade": 2, "valor": 1}],
        }
    )
    assert est.saldo_total(produto) == 10


def test_alterar_preco_do_produto(bling):
    est = mock.app.state.estado
    h = _auth(bling)
    produto = _primeiro_produto(est)
    assert (
        bling.put(f"/Api/v3/produtos/{produto}", json={"preco": 59.9}, headers=h).status_code == 200
    )
    assert est.produtos[produto]["preco"] == 59.9
    est.janelas.clear()
    assert bling.put("/Api/v3/produtos/1", json={"preco": 1}, headers=h).status_code == 404


def test_situacoes_do_modulo_de_vendas(bling):
    h = _auth(bling)
    modulo = bling.get("/Api/v3/situacoes/modulos", headers=h).json()["data"][0]
    mock.app.state.estado.janelas.clear()
    situacoes = bling.get(f"/Api/v3/situacoes/modulos/{modulo['id']}", headers=h).json()["data"]
    assert {s["id"] for s in situacoes} >= {6, 9, 12}


def test_pedido_com_produto_inexistente_lista_o_campo(bling):
    est = mock.app.state.estado
    resp = bling.post(
        "/Api/v3/pedidos/vendas",
        json={
            "contato": {"id": next(iter(est.contatos))},
            "itens": [{"produto": {"id": 1}, "quantidade": 1, "valor": 1}],
        },
        headers=_auth(bling),
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["fields"][0]["element"] == "itens[0].produto.id"


# --- limites e caos ---------------------------------------------------------------


def test_quarta_requisicao_no_mesmo_segundo_da_429(bling):
    est = mock.app.state.estado
    est.relogio = lambda: 5000.0  # relógio parado: tudo no mesmo segundo
    h = _auth(bling)
    status = [bling.get("/Api/v3/depositos", headers=h).status_code for _ in range(4)]
    assert status == [200, 200, 200, 429]
    assert bling.get("/Api/v3/depositos", headers=h).json()["error"]["type"] == "TOO_MANY_REQUESTS"


def test_fila_de_falhas_forcadas(bling):
    h = _auth(bling)
    assert bling.post("/_caos", json={"proximas": [500, 429, 200]}).status_code == 200
    status = []
    for _ in range(4):
        mock.app.state.estado.janelas.clear()
        status.append(bling.get("/Api/v3/depositos", headers=h).status_code)
    assert status == [500, 429, 200, 200]


def test_taxa_de_erro_aleatoria_respeita_a_proporcao(bling):
    h = _auth(bling)
    bling.post("/_caos", json={"taxa_500": 0.5})
    est = mock.app.state.estado
    falhas = 0
    for _ in range(200):
        est.janelas.clear()
        falhas += bling.get("/Api/v3/depositos", headers=h).status_code == 500
    # Não é sorte: o fixture semeia o sorteio (semente=42), então o número é sempre o mesmo.
    # A faixa só deixa o teste valer se a ordem dos sorteios mudar num refactor.
    assert 70 < falhas < 130


def test_latencia_simulada(bling, monkeypatch):
    dormidas = []
    monkeypatch.setattr(mock.time, "sleep", dormidas.append)
    h = _auth(bling)
    bling.post("/_caos", json={"latencia_ms": 1500})
    assert bling.get("/Api/v3/depositos", headers=h).status_code == 200
    assert dormidas == [1.5]


def test_caos_invalido_e_desligar(bling):
    assert bling.post("/_caos", json={"taxa_429": 0.7, "taxa_500": 0.7}).status_code == 422
    bling.post("/_caos", json={"taxa_429": 1})
    assert bling.delete("/_caos").json()["taxa_429"] == 0


def test_reset_volta_aos_dados_iniciais(bling):
    h = _auth(bling)
    bling.post("/Api/v3/produtos", json={"nome": "Extra"}, headers=h)
    bling.post("/_reset")
    assert len(mock.app.state.estado.produtos) == 3


def test_criar_contato_valida_cpf(bling):
    h = _auth(bling)
    ok = bling.post(
        "/Api/v3/contatos", json={"nome": "Ana", "numeroDocumento": "12345678909"}, headers=h
    )
    assert ok.status_code == 201
    mock.app.state.estado.janelas.clear()
    ruim = bling.post("/Api/v3/contatos", json={"nome": "Ana", "numeroDocumento": "123"}, headers=h)
    assert ruim.status_code == 400
    assert ruim.json()["error"]["fields"][0]["element"] == "numeroDocumento"
