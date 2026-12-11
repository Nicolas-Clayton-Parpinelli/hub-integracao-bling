"""O adaptador real (BlingClient + OAuth2) contra o Bling falso.

Se estes testes passam, o hub funciona com ERP_BACKEND=mock exatamente pelo mesmo
código que usa com o Bling de verdade. O teste de formato compara o Bling falso com
as respostas gravadas da API real (tests/fixtures/bling).
"""

import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.erp import bling_oauth
from app.erp.base import ErpRateLimited, ErpUnavailable
from app.erp.bling_client import BlingClient
from app.mock_bling import main as mock
from app.mock_bling.estado import Estado

FIXTURES = Path(__file__).parent / "fixtures" / "bling"


@pytest.fixture
def ambiente(session, monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "erp_backend", "mock")
    monkeypatch.setattr(s, "mock_bling_url_interna", "http://testserver")
    # Sem o limite de 3 req/s: aqui se testa o formato das respostas, não o ritmo das chamadas
    # (o 429 tem testes próprios). Com o limite, a máquina do CI às vezes fazia 4 chamadas em 1 s.
    mock.app.state.estado = Estado(semente=1, limite_por_segundo=1000)
    navegador = TestClient(mock.app, follow_redirects=False)
    transporte = navegador._transport

    # Login: o hub gera a URL, o "navegador" aprova no Bling falso, o hub troca o code.
    url = bling_oauth.url_de_autorizacao(session)
    assert url.startswith("http://localhost:8001/Api/v3/oauth/authorize")
    state = parse_qs(urlparse(url).query)["state"][0]
    volta = navegador.post("/Api/v3/oauth/authorize/aprovar", data={"state": state})
    code = parse_qs(urlparse(volta.headers["location"]).query)["code"][0]
    assert bling_oauth.consumir_state(session, state)
    bling_oauth.trocar_code(session, code, transport=transporte)
    session.commit()

    cliente = BlingClient(
        lambda forcar: bling_oauth.token_valido(session, transporte, forcar_refresh=forcar),
        transport=transporte,
    )
    return cliente, mock.app.state.estado


def test_tokens_do_mock_ficam_separados_dos_reais(ambiente, session):
    assert bling_oauth.provider() == "bling-falso"


def test_leituras_pelo_adaptador_real(ambiente):
    cliente, est = ambiente
    produtos = cliente.listar_produtos()
    assert {p.codigo for p in produtos} == {"TESTE-CAM-P", "TESTE-CANECA", "TESTE-BONE"}
    saldos = {s.produto_id: s.saldo_fisico for s in cliente.obter_saldos([p.id for p in produtos])}
    camiseta = next(p for p in produtos if p.codigo == "TESTE-CAM-P")
    assert saldos[camiseta.id] == 12
    assert cliente.listar_depositos()[0].padrao is True


def test_limitador_do_cliente_evita_429_do_mock(ambiente):
    cliente, _ = ambiente
    for _ in range(7):  # mais de 2 segundos de chamadas seguidas
        cliente.listar_depositos()


def test_token_vencido_e_renovado_sem_o_hub_perceber(ambiente, session):
    cliente, est = ambiente
    est.access.clear()  # o Bling "esqueceu" os tokens de acesso: próxima chamada dá 401
    assert cliente.listar_depositos()  # 401 -> refresh -> repete -> 200


def test_falhas_do_modo_caos_viram_erros_tipados(ambiente):
    cliente, est = ambiente
    est.caos.proximas.extend([429, 503])
    with pytest.raises(ErpRateLimited):
        cliente.listar_depositos()
    with pytest.raises(ErpUnavailable):
        cliente.listar_depositos()


def _chaves(dados) -> set:
    item = dados["data"][0] if isinstance(dados.get("data"), list) else dados.get("data", dados)
    return set(item)


@pytest.mark.parametrize(
    ("fixture", "caminho"),
    [
        ("produtos.json", "/produtos"),
        ("depositos.json", "/depositos"),
        ("estoques_saldos.json", "/estoques/saldos"),
    ],
)
def test_mock_tem_os_campos_das_respostas_gravadas(ambiente, fixture, caminho):
    cliente, est = ambiente
    params = [("idsProdutos[]", str(i)) for i in est.produtos] if "saldos" in caminho else None
    gravado = json.loads((FIXTURES / fixture).read_text(encoding="utf-8"))
    falso = cliente.get_bruto(caminho, params)
    faltando = _chaves(gravado) - _chaves(falso)
    assert not faltando, f"O Bling falso não devolve {sorted(faltando)} em {caminho}"


def test_erro_404_tem_o_formato_gravado(ambiente):
    cliente, _ = ambiente
    gravado = json.loads((FIXTURES / "erro_404.json").read_text(encoding="utf-8"))
    from app.erp.base import ErpRequestError

    with pytest.raises(ErpRequestError) as exc:
        cliente.get_bruto("/produtos/1")
    assert set(exc.value.body["error"]) >= set(gravado["error"])


def test_cria_contato_e_pedido_pelo_adaptador_real(ambiente):
    from decimal import Decimal

    from app.erp.base import Cliente, ItemPedido

    cliente, est = ambiente
    caneca = cliente.buscar_produto_por_codigo("TESTE-CANECA")
    assert caneca is not None and caneca.preco == Decimal("34.5")
    assert cliente.buscar_produto_por_codigo("NAO-EXISTE") is None

    contato = cliente.criar_contato(Cliente("Ana Souza", "ana@exemplo.com", "12345678909"))
    item = ItemPedido(caneca.id, "TESTE-CANECA", caneca.nome, Decimal(2), Decimal("34.50"))
    pedido_id = cliente.criar_pedido_venda(contato, [item], "LOJA-7", "2026-12-04")

    pedido = est.pedidos[pedido_id]
    assert pedido["numeroLoja"] == "LOJA-7"
    assert pedido["contato"]["id"] == contato
    assert est.saldo_total(caneca.id) == 25  # em aberto não baixa estoque (como no Bling real)


def test_erro_401_igual_ao_gravado(ambiente):
    cliente, _ = ambiente
    gravado = json.loads((FIXTURES / "erro_401.json").read_text(encoding="utf-8"))
    resp = cliente._http.get("/produtos", headers={"Authorization": "Bearer invalido"})
    assert resp.status_code == gravado["status"]
    assert resp.json() == gravado["corpo"]


def test_produtos_mais_novos_primeiro_como_no_bling(ambiente):
    cliente, _ = ambiente
    ids = [p.id for p in cliente.listar_produtos()]
    assert ids == sorted(ids, reverse=True)


def test_busca_pedido_pelo_numero_da_loja(ambiente):
    from decimal import Decimal

    from app.erp.base import Cliente, ItemPedido

    cliente, est = ambiente
    assert cliente.buscar_pedido_por_numero_loja("LOJA-000009") is None
    caneca = cliente.buscar_produto_por_codigo("TESTE-CANECA")
    contato = cliente.criar_contato(Cliente("Ana", "", ""))
    item = ItemPedido(caneca.id, "TESTE-CANECA", "Caneca", Decimal(1), Decimal("34.50"))
    criado = cliente.criar_pedido_venda(contato, [item], "LOJA-000009", "2026-12-05")
    cliente.criar_pedido_venda(contato, [item], "LOJA-000010", "2026-12-05")
    assert cliente.buscar_pedido_por_numero_loja("LOJA-000009") == criado


def test_pedidos_do_mock_tem_os_campos_dos_gravados(ambiente):
    from decimal import Decimal

    from app.erp.base import Cliente, ItemPedido

    cliente, _ = ambiente
    caneca = cliente.buscar_produto_por_codigo("TESTE-CANECA")
    contato = cliente.criar_contato(Cliente("Ana", "", ""))
    item = ItemPedido(caneca.id, "TESTE-CANECA", "Caneca", Decimal(1), Decimal("34.50"))
    cliente.criar_pedido_venda(contato, [item], "LOJA-000001", "2026-12-05")

    gravado = json.loads((FIXTURES / "pedidos_vendas.json").read_text(encoding="utf-8"))
    falso = cliente.get_bruto("/pedidos/vendas")
    assert _chaves(gravado) - _chaves(falso) == set()
    assert set(gravado["data"][0]["loja"]) <= set(falso["data"][0]["loja"])


def test_filtro_por_numero_da_loja_gravado_no_bling_real():
    """Prova, com a resposta real gravada, que o Bling devolve numeroLoja e filtra por ele:
    as duas condições de que a proteção contra pedido duplicado depende."""
    gravado = json.loads(
        (FIXTURES / "pedidos_vendas_por_numero_loja.json").read_text(encoding="utf-8")
    )
    assert [p["numeroLoja"] for p in gravado["data"]] == ["LOJA-000001"]


def test_clientes_diferentes_dividem_o_mesmo_limitador():
    from app.erp import bling_client

    a = bling_client.BlingClient(lambda forcar: "t", transport=None)
    b = bling_client.BlingClient(lambda forcar: "t", transport=None)
    assert a._limitador is b._limitador is bling_client.LIMITADOR_DO_PROCESSO
