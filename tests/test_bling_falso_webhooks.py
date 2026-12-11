"""O Bling falso envia avisos como o real: assinados, repetidos, fora de ordem, com nova
tentativa e desativação depois de muitas falhas."""

import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app as hub
from app.mock_bling.estado import Estado
from app.mock_bling.webhooks import ESPERA_ENTRE_TENTATIVAS_S, Emissor
from app.webhooks.recebimento import assinatura_valida

SEGREDO = "segredo-local"


class Carteiro:
    """Registra as entregas e responde com o status que o teste mandar."""

    def __init__(self, status=200):
        self.status, self.entregas = status, []

    def __call__(self, url, corpo, cabecalhos):
        self.entregas.append((corpo, cabecalhos))
        return self.status


def _montar(status=200):
    est = Estado(semente=1)
    agora = [0.0]
    carteiro = Carteiro(status)
    emissor = Emissor(
        lambda: est, "http://hub/webhooks/bling-falso", SEGREDO, carteiro, lambda: agora[0]
    )
    return est, emissor, carteiro, agora


def test_dados_iniciais_nao_geram_aviso():
    est, emissor, carteiro, _ = _montar()
    assert emissor.entregar_pendentes() == 0 and carteiro.entregas == []


def test_aviso_tem_envelope_e_assinatura_do_bling():
    est, emissor, carteiro, _ = _montar()
    pid = sorted(est.produtos)[0]
    est.lancar_estoque(pid, est.deposito_padrao, "E", __import__("decimal").Decimal(3), "")
    emissor.entregar_pendentes()

    corpo, cab = carteiro.entregas[0]
    env = json.loads(corpo)
    assert set(env) == {"eventId", "date", "version", "event", "companyId", "data"}
    assert env["event"] == "stock.updated" and env["data"]["produto"]["id"] == pid
    assert assinatura_valida(SEGREDO, corpo, cab["X-Bling-Signature-256"])


def test_pedido_gera_aviso_e_atendido_gera_aviso_de_estoque():
    est, emissor, carteiro, _ = _montar()
    pid = sorted(est.produtos)[0]
    est.criar_pedido(
        {"contato": {"id": next(iter(est.contatos))}, "numeroLoja": "LOJA-9",
         "itens": [{"produto": {"id": pid}, "quantidade": 1, "valor": 10}]}
    )  # fmt: skip
    pedido = next(iter(est.pedidos))
    est.mudar_situacao(pedido, 9)  # Atendido: lança o estoque
    emissor.entregar_pendentes()
    eventos = [json.loads(c)["event"] for c, _ in carteiro.entregas]
    assert eventos == ["order.created", "stock.updated", "order.updated"]


def test_modo_repetir_e_fora_de_ordem():
    est, emissor, carteiro, _ = _montar()
    est.caos.duplicar_webhooks, est.caos.embaralhar_webhooks = 3, True
    est.emitir("stock.updated", {"produto": {"id": 1}})
    est.emitir("stock.updated", {"produto": {"id": 2}})
    emissor.entregar_pendentes()
    ids = [json.loads(c)["data"]["produto"]["id"] for c, _ in carteiro.entregas]
    assert ids == [2, 2, 2, 1, 1, 1]
    assert (
        len({json.loads(c)["eventId"] for c, _ in carteiro.entregas}) == 2
    )  # mesmo eventId nas cópias


def test_falha_tenta_de_novo_e_depois_desativa():
    est, emissor, carteiro, agora = _montar(status=500)
    est.emitir("stock.updated", {"produto": {"id": 1}})
    emissor.entregar_pendentes()
    for espera in ESPERA_ENTRE_TENTATIVAS_S:
        agora[0] += espera
        emissor.entregar_pendentes()
    assert len(carteiro.entregas) == 1 + len(ESPERA_ENTRE_TENTATIVAS_S)
    assert emissor.desativados == {"stock"}

    est.emitir("stock.updated", {"produto": {"id": 2}})
    emissor.entregar_pendentes()
    assert len(carteiro.entregas) == 1 + len(ESPERA_ENTRE_TENTATIVAS_S)  # desativado: nada sai


def test_ponta_a_ponta_bling_falso_para_o_hub(session, monkeypatch):
    """Aviso gerado pelo Bling falso, entregue ao hub de verdade (em processo), 50 vezes."""
    monkeypatch.setattr(get_settings(), "erp_backend", "mock")
    hub_cliente = TestClient(hub)

    def entregar_no_hub(url, corpo, cab):
        return hub_cliente.post("/webhooks/bling-falso", content=corpo, headers=cab).status_code

    est = Estado(semente=1)
    emissor = Emissor(lambda: est, "x", get_settings().mock_bling_client_secret, entregar_no_hub)
    est.caos.duplicar_webhooks = 50
    est.emitir("stock.updated", {"produto": {"id": sorted(est.produtos)[0]}})
    emissor.entregar_pendentes()

    resumo = hub_cliente.get("/webhooks/resumo", headers={"X-Admin-Token": "admin-teste"}).json()
    assert resumo["unicos"] == 1 and resumo["descartados_por_duplicidade"] == 49
    assert resumo["por_status"] == {"enfileirado": 1}


@pytest.mark.parametrize("valor", [0, 101])
def test_caos_valida_repeticoes(valor):
    from app.mock_bling import main as mock

    c = TestClient(mock.app)
    assert c.post("/_caos", json={"duplicar_webhooks": valor}).status_code == 422


def test_estoque_sem_aviso_muda_o_saldo_e_nao_emite_nada():
    est = Estado(semente=1)
    pid = next(i for i, p in est.produtos.items() if p["codigo"] == "TESTE-CAM-P")
    assert est.definir_saldo_sem_aviso("TESTE-CAM-P", Decimal(20))
    assert est.saldo_total(pid) == 20
    assert len(est.saida) == 0
    assert not est.definir_saldo_sem_aviso("NAO-EXISTE", Decimal(1))


def test_aviso_repetido_sai_n_vezes_com_o_mesmo_event_id():
    from app.mock_bling.webhooks import Emissor

    est = Estado(semente=1)
    enviados = []
    emissor = Emissor(
        lambda: est, "http://hub", "s", enviar=lambda url, corpo, cab: enviados.append(corpo) or 200
    )
    assert est.aviso_de_estoque_repetido("TESTE-CANECA", 50)
    emissor.entregar_pendentes()
    assert len(enviados) == 50 and len(set(enviados)) == 1
    assert b"_copias" not in enviados[0]


def test_entrada_sem_aviso_soma_e_nao_emite():
    est = Estado(semente=1)
    pid = next(i for i, p in est.produtos.items() if p["codigo"] == "TESTE-CAM-P")
    antes = est.saldo_total(pid)
    assert est.entrada_sem_aviso("TESTE-CAM-P", Decimal(8))
    assert est.saldo_total(pid) == antes + 8 and len(est.saida) == 0


def test_pendentes_conta_saida_e_novas_tentativas():
    """O e2e espera isto chegar a 0 em vez de dormir um tempo fixo."""
    est, emissor, carteiro, agora = _montar(status=500)
    assert emissor.pendentes() == 0
    pid = sorted(est.produtos)[0]
    est.lancar_estoque(pid, est.deposito_padrao, "E", Decimal(3), "")
    assert emissor.pendentes() == 1  # na saída
    emissor.entregar_pendentes()
    assert emissor.pendentes() == 1  # o hub respondeu 500: aguardando nova tentativa
    carteiro.status = 200
    agora[0] += ESPERA_ENTRE_TENTATIVAS_S[0]
    emissor.entregar_pendentes()
    assert emissor.pendentes() == 0
