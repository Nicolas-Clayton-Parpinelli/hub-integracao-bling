"""Estoque do ERP para a loja: disponível = saldo no ERP − reservas (ADR 0005)."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.erp.base import ErpUnavailable
from app.fila import worker
from app.models import EstoqueSincronizado, Pedido, Tarefa
from tests.ajuda_fila import ErpFalso, client, drenar, enviar_webhook

CANECA, CAMISETA = "TESTE-CANECA", "TESTE-CAM-P"


@pytest.fixture
def erp(monkeypatch):
    falso = ErpFalso()
    falso.catalogo["TESTE-BONE"] = 503
    falso.saldos = {501: Decimal(25), 502: Decimal(12), 503: Decimal(0)}  # caneca, camiseta, boné
    monkeypatch.setattr(worker, "criar_erp_client", lambda sessao: falso)
    monkeypatch.setattr(get_settings(), "admin_token", "admin-teste")
    return falso


def compra(numero, camisetas=0, canecas=0):
    itens = []
    if camisetas:
        itens.append(
            {
                "sku": CAMISETA,
                "descricao": "Camiseta",
                "quantidade": camisetas,
                "preco_unitario": "49.90",
            }
        )
    if canecas:
        itens.append(
            {"sku": CANECA, "descricao": "Caneca", "quantidade": canecas, "preco_unitario": "34.50"}
        )
    dados = {"id_externo": numero, "cliente": {"nome": "Ana Souza"}, "itens": itens}
    return enviar_webhook(dados).json()["pedido_id"]


def _sync(sku):
    with Session(get_engine()) as s:
        return s.get(EstoqueSincronizado, sku)


# --- o modelo ---------------------------------------------------------------------


def test_aceite_dois_pedidos_em_aberto_como_na_conta_real(session, erp, loja_falsa):
    """Bling com 12 camisetas e 25 canecas; pedidos em aberto: (1 cam, 2 can) e (2 cam, 4 can).
    O Bling não desconta pedido em aberto, então o hub desconta: 12−3 = 9 e 25−6 = 19."""
    compra("LOJA-000001", camisetas=1, canecas=2)
    compra("LOJA-000002", camisetas=2, canecas=4)
    drenar()
    assert loja_falsa.estoque == {CAMISETA: 9, CANECA: 19}
    assert _sync(CANECA).reservas == 6 and _sync(CANECA).saldo_erp == 25


def test_recalculo_atualiza_a_data(session, erp, loja_falsa):
    """O GET /estoque mostrava a data da primeira sincronização mesmo com o saldo novo."""
    compra("LOJA-000001", camisetas=1)
    drenar()
    with Session(get_engine()) as s:
        s.execute(
            update(EstoqueSincronizado)
            .where(EstoqueSincronizado.sku == CAMISETA)
            .values(atualizado_em=datetime(2026, 1, 1, tzinfo=UTC))
        )
        s.commit()
    erp.saldos[502] = Decimal(11)
    compra("LOJA-000002", camisetas=1)
    drenar()
    assert _sync(CAMISETA).atualizado_em > datetime(2026, 1, 2, tzinfo=UTC)
    assert loja_falsa.estoque[CAMISETA] == 9


def test_pedido_ainda_nao_enviado_reserva(session, erp, loja_falsa):
    erp.falhas = [ErpUnavailable("Bling fora")]  # o envio falha: o pedido fica na fila
    pid = compra("LOJA-000001", canecas=2)
    drenar()
    with Session(get_engine()) as s:
        assert s.get(Pedido, pid).status == "na_fila"
    assert loja_falsa.estoque[CANECA] == 23


@pytest.mark.parametrize("status", ["aguardando_login", "erro"])
def test_pedido_parado_ou_na_fila_de_mortos_reserva(session, erp, loja_falsa, status):
    pid = compra("LOJA-000001", canecas=2)
    with Session(get_engine()) as s:  # o cliente comprou: até alguém resolver, reserva
        s.execute(update(Tarefa).values(status="concluida").where(Tarefa.tipo == "enviar_pedido"))
        s.execute(update(Pedido).where(Pedido.id == pid).values(status=status))
        s.commit()
    drenar()
    assert loja_falsa.estoque[CANECA] == 23


@pytest.mark.parametrize(("situacao", "esperado"), [(9, 25), (12, 25), (15, 23), (6, 23)])
def test_situacao_no_erp_decide_a_reserva(session, erp, loja_falsa, situacao, esperado):
    """9 Atendido e 12 Cancelado não reservam; Em aberto (6) e situação que o hub não
    conhece (15) continuam reservando (na dúvida, vende de menos)."""
    pid = compra("LOJA-000001", canecas=2)
    drenar()
    erp.situacoes[7001] = situacao
    with Session(get_engine()) as s:
        s.execute(update(Pedido).where(Pedido.id == pid).values(erp_situacao_id=None))
        s.commit()
    client_resync()
    assert loja_falsa.estoque[CANECA] == esperado
    with Session(get_engine()) as s:
        assert s.get(Pedido, pid).erp_situacao_id == situacao  # relido e guardado


def test_pedido_excluido_no_erp_nao_reserva(session, erp, loja_falsa):
    compra("LOJA-000001", canecas=2)
    drenar()
    erp.pedidos.clear()
    client_resync()
    assert loja_falsa.estoque[CANECA] == 25


def test_modo_em_que_o_erp_ja_desconta_os_pedidos_em_aberto(session, erp, loja_falsa, monkeypatch):
    monkeypatch.setattr(get_settings(), "erp_reserva_pedidos_em_aberto", True)
    erp.saldos[501] = Decimal(23)  # o próprio ERP já tirou as 2 do pedido em aberto
    compra("LOJA-000001", canecas=2)
    drenar()
    assert loja_falsa.estoque[CANECA] == 23  # não desconta de novo


def test_atendido_que_baixa_o_saldo_nao_desconta_duas_vezes(session, erp, loja_falsa):
    compra("LOJA-000001", canecas=2)
    drenar()
    assert loja_falsa.estoque[CANECA] == 23
    # No ERP: o pedido vira Atendido e o estoque é lançado (25 -> 23); o aviso chega.
    erp.situacoes[7001], erp.saldos[501] = 9, Decimal(23)
    aviso_de_pedido(7001)
    drenar()
    assert loja_falsa.estoque[CANECA] == 23  # e não 21


def test_erro_ao_reler_a_situacao_nao_manda_valor_a_loja(session, erp, loja_falsa, monkeypatch):
    compra("LOJA-000001", canecas=2)
    drenar()
    loja_falsa.chamadas.clear()
    with Session(get_engine()) as s:
        s.execute(update(Pedido).values(erp_situacao_id=None))
        s.commit()

    def fora_do_ar(_):
        raise ErpUnavailable("Bling fora")

    monkeypatch.setattr(erp, "obter_pedido_venda", fora_do_ar)
    client_resync()
    # A caneca tem um pedido cuja situação não deu para reler: sem a conta certa, nada vai à loja.
    assert not any(sku == CANECA for sku, _, _ in loja_falsa.chamadas)
    with Session(get_engine()) as s:
        pendentes = s.scalars(
            select(Tarefa.chave).where(
                Tarefa.tipo == "recalcular_estoque", Tarefa.status == "pendente"
            )
        ).all()
    assert pendentes == [f"estoque:sku:{CANECA}"]  # vai tentar de novo


def test_sku_so_na_loja_e_sku_so_no_erp(session, erp, loja_falsa):
    loja_falsa.skus.append("SO-NA-LOJA")
    client_resync()
    assert _sync("SO-NA-LOJA").situacao == "sem_erp"
    assert "SO-NA-LOJA" not in loja_falsa.estoque  # não zera um produto que o ERP não conhece

    loja_falsa.skus.remove(CAMISETA)
    client_resync(apenas=[CAMISETA])  # ex.: aviso de estoque de um produto que a loja tirou
    assert _sync(CAMISETA).situacao == "sem_loja"


# --- a corrida do checkout ----------------------------------------------------------


def test_venda_no_meio_do_calculo_e_corrigida_pela_tarefa_seguinte(session, erp, loja_falsa):
    """O cálculo lê 25, uma venda de 3 entra, o valor antigo (25) chega à loja depois.
    A venda enfileirou outro recálculo; no fim a loja fica certa (22)."""
    original = loja_falsa.atualizar_produto
    vendeu = []

    def venda_no_meio(sku, disponivel_erp=None, preco=None, calculado_em=None):
        if sku == CANECA and not vendeu:
            vendeu.append(compra("LOJA-000009", canecas=3))  # entra antes do valor chegar
        return original(sku, disponivel_erp, preco, calculado_em)

    loja_falsa.atualizar_produto = venda_no_meio
    client_resync(apenas=[CANECA])
    assert loja_falsa.chamadas[0] == (CANECA, 25, None)  # valor velho chegou
    drenar()
    assert loja_falsa.estoque[CANECA] == 22


# --- preço ---------------------------------------------------------------------------


def test_preco_muda_no_erp_e_vai_para_a_loja(session, erp, loja_falsa):
    erp.precos[CANECA] = Decimal("39.90")
    aviso_de_produto(501)
    drenar()
    assert loja_falsa.precos[CANECA] == Decimal("39.90")


def test_preco_de_produto_que_a_loja_nao_vende(session, erp, loja_falsa):
    erp.catalogo["SO-NO-ERP"] = 777
    aviso_de_produto(777)
    drenar()
    assert "SO-NO-ERP" not in loja_falsa.precos


# --- ressincronização ---------------------------------------------------------------


def test_ressincronizar_exige_token_e_agrupa(session, erp, loja_falsa):
    assert client.post("/estoque/ressincronizar").status_code == 401
    r1 = client.post("/estoque/ressincronizar", headers={"X-Admin-Token": "admin-teste"}).json()
    r2 = client.post("/estoque/ressincronizar", headers={"X-Admin-Token": "admin-teste"}).json()
    assert r1 == {"skus": 3, "enfileirados": 3, "ja_na_fila": 0}
    assert r2 == {"skus": 3, "enfileirados": 0, "ja_na_fila": 3}
    drenar()
    assert loja_falsa.estoque == {CAMISETA: 12, CANECA: 25, "TESTE-BONE": 0}
    assert {
        e["sku"] for e in client.get("/estoque", headers={"X-Admin-Token": "admin-teste"}).json()
    } == {CAMISETA, CANECA, "TESTE-BONE"}


# --- ajudas -----------------------------------------------------------------------


def client_resync(apenas=None):
    if apenas:
        from app.estoque.chaves import TAREFA_RECALCULAR_ESTOQUE, chave_estoque_sku
        from app.fila import fila

        with Session(get_engine()) as s:
            for sku in apenas:
                fila.enfileirar(s, TAREFA_RECALCULAR_ESTOQUE, chave=chave_estoque_sku(sku))
            s.commit()
        worker.processar_uma()
        return
    client.post("/estoque/ressincronizar", headers={"X-Admin-Token": "admin-teste"})
    drenar()


def _aviso(evento, dados, event_id):
    import json

    from app.mock_bling.webhooks import assinar

    corpo = json.dumps(
        {"eventId": event_id, "event": evento, "companyId": "c", "date": "", "data": dados}
    ).encode()
    return client.post(
        "/webhooks/bling",
        content=corpo,
        headers={"X-Bling-Signature-256": assinar(get_settings().bling_client_secret, corpo)},
    )


def aviso_de_pedido(erp_id):
    assert _aviso("order.updated", {"id": erp_id}, f"ped-{erp_id}").status_code == 200


def aviso_de_produto(erp_id):
    assert _aviso("product.updated", {"id": erp_id}, f"prod-{erp_id}").status_code == 200


def test_tarefas_de_recalculo_enfileiradas_pela_compra(session, erp):
    compra("LOJA-000001", camisetas=1, canecas=1)
    with Session(get_engine()) as s:
        chaves = set(s.scalars(select(Tarefa.chave).where(Tarefa.tipo == "recalcular_estoque")))
    assert chaves == {f"estoque:sku:{CAMISETA}", f"estoque:sku:{CANECA}"}
