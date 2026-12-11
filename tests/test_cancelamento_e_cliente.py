"""Etapa 10, juiz de integrações: cancelamento de ponta a ponta e cliente que já existe no ERP."""

import json
import threading
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.erp.base import ErpUnavailable
from app.fila import fila, worker
from app.main import app
from app.models import Pedido, Tarefa
from app.pedidos import servico
from app.pedidos.assinatura import assinar
from tests.ajuda_fila import ErpFalso, drenar, enviar_webhook, eventos, pedido_da_loja

client = TestClient(app)
ADMIN = {"X-Admin-Token": "admin-teste"}


@pytest.fixture
def erp(monkeypatch):
    falso = ErpFalso()
    monkeypatch.setattr(worker, "criar_erp_client", lambda sessao: falso)
    return falso


def cancelar(id_externo, contexto="loja->hub cancelamento"):
    corpo = json.dumps({"id_externo": id_externo}).encode()
    cab = {"Content-Type": "application/json"}
    cab.update(assinar(get_settings().loja_webhook_secret, corpo, contexto=contexto))
    return client.post("/webhooks/loja/pedidos/cancelamentos", content=corpo, headers=cab)


def _pedido(pid=1):
    with Session(get_engine()) as s:
        return s.get(Pedido, pid)


# --- dinheiro: o que vai ao ERP é o que o cliente comprou (juiz 5) --------------------


def test_itens_e_valores_chegam_ao_erp(session, erp):
    enviar_webhook(pedido_da_loja())
    drenar()
    contato, itens = erp.itens_enviados["LOJA-000001"]
    assert sorted((i.codigo, i.quantidade, i.valor) for i in itens) == [
        ("TESTE-CAM-P", Decimal(1), Decimal("49.90")),
        ("TESTE-CANECA", Decimal(2), Decimal("34.50")),
    ]
    assert sum(i.quantidade * i.valor for i in itens) == Decimal("118.90")


# --- cancelamento -----------------------------------------------------------------------


def test_cancelar_pedido_enviado_cancela_no_erp(session, erp):
    enviar_webhook(pedido_da_loja())
    drenar()
    erp_id = _pedido().erp_pedido_id
    assert cancelar("LOJA-000001").status_code == 202
    drenar()
    assert erp.mudancas_de_situacao == [(erp_id, get_settings().erp_situacao_cancelado)]
    assert _pedido().status == "cancelado"
    assert "cancelado_no_erp" in eventos(1)


def test_cancelar_duas_vezes_nao_cancela_duas_vezes(session, erp):
    enviar_webhook(pedido_da_loja())
    drenar()
    cancelar("LOJA-000001")
    r = cancelar("LOJA-000001")
    assert r.status_code == 200 and r.json()["duplicado"] is True
    drenar()
    assert len(erp.mudancas_de_situacao) == 1


def test_cancelar_antes_de_ir_ao_erp_nao_cria_nada_la(session, erp):
    enviar_webhook(pedido_da_loja())  # tarefa de envio ainda pendente
    cancelar("LOJA-000001")
    drenar()
    assert erp.criacoes == 0 and erp.mudancas_de_situacao == []
    assert "cancelado_no_erp" in eventos(1)


def test_cancelamento_espera_o_envio_que_esta_rodando(session, erp):
    """Corrida: o cancelamento chega enquanto o pedido é criado no ERP. O envio não pode
    'descancelar' o pedido, e o cancelamento tem de achar o pedido criado e cancelá-lo."""
    from datetime import UTC, datetime, timedelta

    enviar_webhook(pedido_da_loja())
    with Session(get_engine()) as s:
        s.execute(  # só o envio fica vencido: é ele que o worker pega agora
            Tarefa.__table__.update()
            .where(Tarefa.tipo != servico.TAREFA_ENVIAR_PEDIDO)
            .values(proxima_execucao=datetime.now(UTC) + timedelta(hours=1))
        )
        s.commit()
        envio = fila.reivindicar(s)  # o envio começou
        s.commit()
    assert envio.tipo == servico.TAREFA_ENVIAR_PEDIDO
    tentativas_de_cancelar = []
    criar_original = erp.criar_pedido_venda

    def cancelamento_concorrente():
        cancelar("LOJA-000001")  # o cancelamento chega no meio da chamada ao ERP
        with Session(get_engine()) as s:
            try:
                servico.cancelar_no_erp(s, s.get(Pedido, 1), erp)
            except ErpUnavailable as e:  # envio em andamento: a fila tenta de novo depois
                tentativas_de_cancelar.append(e)

    def criar_enquanto_cancelam(*args, **kwargs):
        # Em outra thread, como na produção. Se o cancelamento esperar a transação do envio
        # (trava de linha), ele não termina: o teste falha em vez de travar.
        t = threading.Thread(target=cancelamento_concorrente, daemon=True)
        t.start()
        t.join(timeout=5)
        assert not t.is_alive(), "o cancelamento ficou esperando a chamada ao ERP terminar"
        return criar_original(*args, **kwargs)

    erp.criar_pedido_venda = criar_enquanto_cancelam
    with Session(get_engine()) as s:  # o envio que estava rodando termina
        servico.enviar_ao_erp(s, s.get(Pedido, 1), erp)
        fila.concluir(s, envio)
        s.commit()
    assert len(tentativas_de_cancelar) == 1
    assert erp.criacoes == 1
    assert _pedido().status == "cancelado"  # o envio não "descancelou"
    with Session(get_engine()) as s:
        s.execute(Tarefa.__table__.update().values(proxima_execucao=Tarefa.criado_em))
        s.commit()
    drenar()
    assert erp.mudancas_de_situacao == [(7001, get_settings().erp_situacao_cancelado)]


def test_envio_ja_reivindicado_nao_cria_pedido_cancelado(session, erp):
    """O worker pegou o envio, mas o cancelamento chegou antes de ele ler o pedido."""
    enviar_webhook(pedido_da_loja())
    cancelar("LOJA-000001")
    with Session(get_engine()) as s:
        assert servico.enviar_ao_erp(s, s.get(Pedido, 1), erp) is None
        s.commit()
    assert erp.criacoes == 0
    assert "envio_cancelado" in eventos(1)


def test_cancelamento_com_assinatura_de_pedido_novo_e_recusado(session, erp):
    enviar_webhook(pedido_da_loja())
    assert cancelar("LOJA-000001", contexto="loja->hub").status_code == 401


def test_cancelar_pedido_que_o_hub_nao_conhece(session, erp):
    assert cancelar("LOJA-999999").status_code == 404


def test_pedido_cancelado_nao_reserva_estoque(session, erp):
    from app.estoque import sincronizacao

    enviar_webhook(pedido_da_loja())
    with Session(get_engine()) as s:
        assert sincronizacao.reservas_do_sku(s, erp, "TESTE-CANECA") == 2
    cancelar("LOJA-000001")
    with Session(get_engine()) as s:
        assert sincronizacao.reservas_do_sku(s, erp, "TESTE-CANECA") == 0


# --- cliente que já existe no ERP ------------------------------------------------------


def test_cliente_que_ja_existe_no_erp_nao_e_criado_de_novo(session, erp):
    erp.contatos_existentes["12345678909"] = 4242
    enviar_webhook(pedido_da_loja())
    drenar()
    assert erp.contatos == []  # nada criado
    assert erp.itens_enviados["LOJA-000001"][0] == 4242


def test_falha_depois_do_contato_nao_cria_o_contato_de_novo(session, erp):
    erp.falhas = [ErpUnavailable("Bling 500")]  # o pedido falha DEPOIS do contato criado
    enviar_webhook(pedido_da_loja())
    drenar()
    from tests.ajuda_fila import vencer_esperas

    vencer_esperas()
    drenar()
    assert len(erp.contatos) == 1 and erp.criacoes == 1


def test_envio_que_falha_depois_do_cancelamento_nao_descancela(session, erp):
    """Juiz de concorrência (rodada 2): o cancelamento chega durante o envio, e o envio FALHA.
    Antes, o registro da falha trocava "cancelado" por "na_fila"; o cancelamento concluía com
    "nada a cancelar" e a nova tentativa criava no ERP um pedido que o cliente cancelou."""
    from tests.ajuda_fila import vencer_esperas

    enviar_webhook(pedido_da_loja())

    def falha_enquanto_cancelam(*args, **kwargs):
        t = threading.Thread(target=cancelar, args=("LOJA-000001",), daemon=True)
        t.start()
        t.join(timeout=5)
        assert not t.is_alive()
        raise ErpUnavailable("Bling 500")

    erp.criar_pedido_venda = falha_enquanto_cancelam
    drenar()
    assert _pedido().status == "cancelado"
    for _ in range(3):  # as novas tentativas e o cancelamento rodam até a fila esvaziar
        vencer_esperas()
        drenar()
    assert _pedido().status == "cancelado"
    assert erp.criacoes == 0  # nunca chegou ao ERP


def test_reaper_nao_troca_cancelado_por_erro(session, erp):
    from datetime import UTC, datetime, timedelta

    enviar_webhook(pedido_da_loja())
    with Session(get_engine()) as s:
        s.execute(  # só o envio fica vencido
            Tarefa.__table__.update()
            .where(Tarefa.tipo != servico.TAREFA_ENVIAR_PEDIDO)
            .values(proxima_execucao=datetime.now(UTC) + timedelta(hours=1))
        )
        s.commit()
        envio = fila.reivindicar(s)  # o worker pegou o envio...
        s.commit()
    cancelar("LOJA-000001")  # ... o cliente cancelou ...
    with Session(get_engine()) as s:  # ... e o worker morreu na última tentativa
        s.execute(
            Tarefa.__table__.update()
            .where(Tarefa.id == envio.id)
            .values(
                lease_ate=datetime.now(UTC) - timedelta(minutes=1),
                tentativas=get_settings().fila_max_tentativas,
            )
        )
        s.commit()
        fila.recolher_leases_vencidos(s)
    assert _pedido().status == "cancelado"
