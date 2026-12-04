import json
from decimal import Decimal
from pathlib import Path

import httpx2
import pytest

from app.erp.base import ErpAuthError, ErpRateLimited, ErpRequestError, ErpUnavailable
from app.erp.bling_client import BlingClient, LimitadorDeTaxa

FIXTURES = Path(__file__).parent / "fixtures" / "bling"


def _fixture(nome):
    return json.loads((FIXTURES / nome).read_text(encoding="utf-8"))


class SemEspera(LimitadorDeTaxa):
    def aguardar(self):
        pass


def _cliente(handler, tokens=None):
    pedidos_de_token = []

    def obter_token(forcar):
        pedidos_de_token.append(forcar)
        return (tokens or {}).get(forcar, "token-ok")

    c = BlingClient(obter_token, transport=httpx2.MockTransport(handler), limitador=SemEspera())
    return c, pedidos_de_token


def test_lista_produtos_e_manda_bearer():
    vistos = []

    def handler(req):
        vistos.append(req)
        return httpx2.Response(200, json=_fixture("produtos.json"))

    c, _ = _cliente(handler)
    produtos = c.listar_produtos()

    assert vistos[0].url.path == "/Api/v3/produtos"
    assert vistos[0].headers["authorization"] == "Bearer token-ok"
    assert produtos and all(isinstance(p.preco, Decimal) for p in produtos)


def test_saldos_mandam_ids_no_formato_do_bling():
    vistos = []

    def handler(req):
        vistos.append(req)
        return httpx2.Response(200, json=_fixture("estoques_saldos.json"))

    c, _ = _cliente(handler)
    saldos = c.obter_saldos([11, 22])

    assert vistos[0].url.params.get_list("idsProdutos[]") == ["11", "22"]
    assert saldos[0].saldo_fisico == Decimal(
        str(_fixture("estoques_saldos.json")["data"][0]["saldoFisicoTotal"])
    )


def test_saldos_sem_ids_nao_chama_a_api():
    c, _ = _cliente(lambda req: pytest.fail("não deveria chamar"))
    assert c.obter_saldos([]) == []


def test_lista_depositos():
    c, _ = _cliente(lambda req: httpx2.Response(200, json=_fixture("depositos.json")))
    assert any(d.padrao for d in c.listar_depositos())


def test_401_renova_o_token_uma_vez_e_repete():
    respostas = [httpx2.Response(401), httpx2.Response(200, json={"data": []})]
    c, pedidos = _cliente(lambda req: respostas.pop(0), tokens={False: "velho", True: "novo"})
    assert c.listar_depositos() == []
    assert pedidos == [False, True]


def test_401_depois_de_renovar_exige_login():
    c, _ = _cliente(lambda req: httpx2.Response(401))
    with pytest.raises(ErpAuthError):
        c.listar_depositos()


@pytest.mark.parametrize(
    ("status", "erro"),
    [(429, ErpRateLimited), (500, ErpUnavailable), (503, ErpUnavailable)],
)
def test_erros_temporarios(status, erro):
    c, _ = _cliente(lambda req: httpx2.Response(status))
    with pytest.raises(erro):
        c.listar_produtos()


def test_erro_de_validacao_guarda_o_corpo():
    corpo = _fixture("erro_404.json")
    c, _ = _cliente(lambda req: httpx2.Response(404, json=corpo))
    with pytest.raises(ErpRequestError) as exc:
        c.listar_produtos()
    assert exc.value.status == 404
    assert exc.value.body == corpo


def test_falha_de_rede_vira_indisponivel():
    def handler(req):
        raise httpx2.ConnectError("sem rede")

    c, _ = _cliente(handler)
    with pytest.raises(ErpUnavailable):
        c.listar_produtos()


def test_limitador_segura_3_por_segundo():
    agora = [0.0]
    dormidas = []

    def dormir(s):
        dormidas.append(s)
        agora[0] += s

    lim = LimitadorDeTaxa(por_segundo=3, relogio=lambda: agora[0], dormir=dormir)
    for _ in range(4):
        lim.aguardar()
    assert agora[0] == pytest.approx(1.0)
    assert len(dormidas) == 3
