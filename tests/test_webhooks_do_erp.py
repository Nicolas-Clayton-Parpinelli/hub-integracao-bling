"""Avisos (webhooks) que o ERP manda ao hub. Ver ADR 0004."""

import json
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.fila import fila, worker
from app.main import app
from app.mock_bling.webhooks import assinar
from app.models import Pedido, Tarefa, WebhookEvento
from tests.ajuda_fila import ErpFalso, client, drenar, enviar_webhook, eventos, pedido_da_loja

SEGREDO_REAL = "segredo-teste"  # BLING_CLIENT_SECRET dos testes (conftest)


@pytest.fixture
def erp(monkeypatch):
    falso = ErpFalso()
    monkeypatch.setattr(worker, "criar_erp_client", lambda sessao: falso)
    return falso


def envelope(evento="stock.updated", event_id="ev-1", **dados):
    return {
        "eventId": event_id,
        "date": "2026-12-05T13:00:00Z",
        "version": "v1",
        "event": evento,
        "companyId": "empresa-1",
        "data": dados or {"produto": {"id": 501}},
    }


def postar(corpo, provider="bling", segredo=SEGREDO_REAL, cliente=client):
    if not isinstance(corpo, bytes):
        corpo = json.dumps(corpo).encode()
    cab = {"Content-Type": "application/json", "X-Bling-Signature-256": assinar(segredo, corpo)}
    return cliente.post(f"/webhooks/{provider}", content=corpo, headers=cab)


def _contar(modelo, **filtro):
    with Session(get_engine()) as s:
        return s.scalar(select(func.count()).select_from(modelo).filter_by(**filtro))


def _evento(event_id):
    with Session(get_engine()) as s:
        return s.scalars(select(WebhookEvento).where(WebhookEvento.event_id == event_id)).one()


# --- duplicidade ------------------------------------------------------------------


def test_cinquenta_copias_ao_mesmo_tempo_viram_um_registro(session, erp):
    corpo = json.dumps(envelope(event_id="ev-50")).encode()
    respostas = []

    def entregar():
        with TestClient(app) as c:  # cada "entrega" com o próprio cliente e conexão
            respostas.append(postar(corpo, cliente=c).status_code)

    threads = [threading.Thread(target=entregar) for _ in range(50)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert respostas == [200] * 50  # todas respondidas com 2xx: o Bling não tenta de novo
    assert _contar(WebhookEvento) == 1
    assert _evento("ev-50").duplicatas == 49
    assert _contar(Tarefa) == 1
    assert (
        client.get("/webhooks/resumo", headers={"X-Admin-Token": "admin-teste"}).json()[
            "descartados_por_duplicidade"
        ]
        == 49
    )


def test_mesmo_evento_de_novo_nao_enfileira_de_novo(session, erp):
    assert postar(envelope()).json()["novo"] is True
    segunda = postar(envelope()).json()
    assert segunda["novo"] is False
    assert _contar(Tarefa) == 1


# --- o que responde 2xx e o que não responde --------------------------------------


def test_assinatura_errada_ou_ausente_da_401_e_nada_e_gravado(session, erp):
    assert postar(envelope(), segredo="outro").status_code == 401
    corpo = json.dumps(envelope()).encode()
    assert client.post("/webhooks/bling", content=corpo).status_code == 401
    assert _contar(WebhookEvento) == 0


def test_assinatura_e_sobre_os_bytes_recebidos(session, erp):
    """Espaços e ordem de chaves esquisitos: se o hub reformatasse o JSON antes de
    conferir, a assinatura não bateria."""
    corpo = b'{ "data":{"produto": {"id":501}},  "event" :"stock.updated","eventId":"ev-x"}\n'
    assert postar(corpo).status_code == 200
    assert _evento("ev-x").status == "enfileirado"


def test_corpo_malformado_mas_assinado_responde_2xx_e_registra(session, erp):
    corpo = b'{"isto nao e": json valido'
    r = postar(corpo)
    assert r.status_code == 200 and r.json()["status"] == "invalido"
    assert postar(corpo).json()["novo"] is False  # o mesmo corpo de novo é duplicata
    assert _contar(Tarefa) == 0


@pytest.mark.parametrize("evento", ["invoice.created", "consumer_invoice.updated"])
def test_evento_sem_tratamento_responde_2xx_e_fica_ignorado(session, erp, evento):
    r = postar(envelope(evento, id=9))
    assert r.status_code == 200 and r.json()["status"] == "ignorado"
    assert _contar(Tarefa) == 0


def test_com_o_bling_real_a_rota_do_simulador_nao_existe(session, erp):
    """O segredo do simulador é público (padrão no repositório): com o Bling real, um aviso
    assinado com ele não pode nem ser gravado no banco (juiz de segurança, rodada 2)."""
    r = postar(envelope(), provider="bling-falso", segredo=get_settings().mock_bling_client_secret)
    assert r.status_code == 404
    assert _contar(WebhookEvento) == 0


def test_provider_desconhecido_da_404(session, erp):
    assert postar(envelope(), provider="tiny").status_code == 404


def test_a_rota_nunca_chama_o_erp(session, monkeypatch):
    def proibido(_):
        raise AssertionError("o webhook não pode chamar o ERP")

    monkeypatch.setattr(worker, "criar_erp_client", proibido)
    assert postar(envelope()).status_code == 200


# --- ordem e agrupamento ----------------------------------------------------------


def test_avisos_fora_de_ordem_levam_ao_estado_atual_do_erp(session, erp):
    from decimal import Decimal

    erp.saldos[501] = Decimal(7)  # o que o ERP tem agora
    # O aviso "mais novo" chega antes do "mais antigo":
    postar(envelope(event_id="ev-novo", produto={"id": 501}, saldoFisicoTotal=7))
    postar(envelope(event_id="ev-velho", produto={"id": 501}, saldoFisicoTotal=12))
    assert _evento("ev-velho").status == "agrupado"  # só uma releitura esperando
    assert _contar(Tarefa) == 1

    while worker.processar_uma():
        pass
    assert erp.leituras_de_saldo == 1
    for ev in ("ev-novo", "ev-velho"):
        assert _evento(ev).status == "processado"
        assert _evento(ev).detalhe.startswith("ERP 7 ")  # o saldo real, não o do aviso


def test_aviso_que_chega_durante_a_releitura_ganha_outra_tarefa(session, erp):
    postar(envelope(event_id="ev-a"))
    with Session(get_engine()) as s:
        em_execucao = fila.reivindicar(s)  # releitura começou
    postar(envelope(event_id="ev-b"))  # mudou de novo enquanto relia

    assert _evento("ev-b").status == "enfileirado"  # NÃO agrupado: senão a mudança se perderia
    assert _contar(Tarefa, status="pendente") == 1
    assert _contar(Tarefa, status="executando") == 1
    assert em_execucao.chave == "estoque:id:501"  # sem cache do SKU ainda: chave pelo id


# --- pedidos ----------------------------------------------------------------------


def test_eco_do_pedido_criado_pelo_hub_vai_para_a_linha_do_tempo(session, erp):
    pid = enviar_webhook(pedido_da_loja("LOJA-000001")).json()["pedido_id"]
    drenar()  # o hub cria o pedido 7001 no ERP
    postar(envelope("order.created", event_id="ev-eco", id=7001, numeroLoja="LOJA-000001"))
    drenar()

    assert _contar(Pedido) == 1  # nunca vira um pedido novo
    assert eventos(pid)[-1] == "confirmado_no_erp"
    assert _evento("ev-eco").status == "processado"


def test_pedido_que_nao_veio_do_hub_e_ignorado(session, erp):
    postar(envelope("order.updated", event_id="ev-outro", id=999))
    worker.processar_uma()
    assert _evento("ev-outro").status == "ignorado"


def test_pedido_excluido_no_erp(session, erp):
    pid = enviar_webhook(pedido_da_loja("LOJA-000001")).json()["pedido_id"]
    drenar()
    erp.pedidos.clear()  # excluído no Bling
    postar(envelope("order.deleted", event_id="ev-del", id=7001))
    drenar()
    assert eventos(pid)[-1] == "excluido_no_erp"


@pytest.mark.parametrize(
    ("evento", "dados"),
    [
        ("stock.updated", {"saldo": 3}),
        ("order.updated", {"numero": 5}),
        ("stock.updated", {"produto": "x"}),
    ],
)
def test_evento_conhecido_sem_id_fica_com_status_proprio(session, erp, evento, dados):
    r = postar(envelope(evento, event_id="ev-semid", **dados))
    assert r.status_code == 200 and r.json()["status"] == "sem_id"
    assert "ID" in _evento("ev-semid").detalhe
    assert _contar(Tarefa) == 0


def test_avisos_simultaneos_nao_esperam_uns_pelos_outros(session, erp, monkeypatch):
    """Um cliente só, num laço de eventos só (como o uvicorn). Se a parte do banco rodasse
    no laço, 8 avisos lentos levariam 8 x 0,3 s; em threads, cerca de 0,3 s."""
    import asyncio
    import time

    import httpx2

    from app.webhooks import recebimento

    original = recebimento.registrar

    import threading

    ao_mesmo_tempo, pico, trava = 0, 0, threading.Lock()

    def lento(*args, **kwargs):
        nonlocal ao_mesmo_tempo, pico
        with trava:
            ao_mesmo_tempo += 1
            pico = max(pico, ao_mesmo_tempo)
        try:
            time.sleep(0.3)  # simula um banco remoto lento
            return original(*args, **kwargs)
        finally:
            with trava:
                ao_mesmo_tempo -= 1

    monkeypatch.setattr(recebimento, "registrar", lento)

    async def enviar_todos():
        transporte = httpx2.ASGITransport(app=app)
        async with httpx2.AsyncClient(transport=transporte, base_url="http://hub") as c:
            corpos = [json.dumps(envelope(event_id=f"ev-par-{n}")).encode() for n in range(8)]
            return await asyncio.gather(
                *[
                    c.post(
                        "/webhooks/bling",
                        content=b,
                        headers={"X-Bling-Signature-256": assinar(SEGREDO_REAL, b)},
                    )
                    for b in corpos
                ]
            )

    respostas = asyncio.run(enviar_todos())
    assert [r.status_code for r in respostas] == [200] * 8
    # Conta quantos estavam gravando juntos, em vez de cronometrar (o tempo variava no CI):
    # atendidos um depois do outro, o pico seria 1.
    assert pico > 1, "os avisos foram atendidos um depois do outro"


def test_aviso_agrupado_que_ficou_sem_tarefa_e_atendido_pela_varredura(session, erp):
    """Corrida do ADR 0004: o aviso foi agrupado à tarefa que o worker já tinha pegado, e a
    releitura terminou sem enxergá-lo (ainda não estava gravado)."""
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import update

    from app.webhooks import processamento

    postar(envelope(event_id="ev-a", produto={"id": 501}))
    postar(envelope(event_id="ev-b", produto={"id": 501}))
    assert _evento("ev-b").status == "agrupado"
    with Session(get_engine()) as s:  # a releitura roda sem ver o ev-b
        s.execute(update(WebhookEvento).where(WebhookEvento.event_id == "ev-b").values(status="x"))
        s.commit()
    while worker.processar_uma():
        pass
    with Session(get_engine()) as s:  # ... e só então o ev-b aparece, já sem tarefa viva
        s.execute(
            update(WebhookEvento)
            .where(WebhookEvento.event_id == "ev-b")
            .values(status="agrupado", recebido_em=datetime.now(UTC) - timedelta(minutes=5))
        )
        s.commit()
        assert processamento.varrer_agrupados(s) == 1
        assert processamento.varrer_agrupados(s) == 0  # não duplica enquanto a tarefa vive
        s.commit()
    while worker.processar_uma():
        pass
    assert _evento("ev-b").status == "processado"


def test_varredura_ignora_aviso_recente_ou_com_tarefa_viva(session, erp):
    from app.webhooks import processamento

    postar(envelope(event_id="ev-a", produto={"id": 501}))
    postar(envelope(event_id="ev-b", produto={"id": 501}))
    with Session(get_engine()) as s:
        assert processamento.varrer_agrupados(s, idade_s=0) == 0  # a tarefa ainda está pendente
