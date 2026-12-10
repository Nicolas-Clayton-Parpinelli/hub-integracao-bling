"""Etapa 10: cada teste aqui reproduz um achado da banca de juízes."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app import retencao
from app.config import get_settings
from app.db import get_engine
from app.fila import fila
from app.loja.main import app as loja_app
from app.loja.models import LojaPedido, LojaPedidoItem, LojaProduto
from app.main import app
from app.models import ReconciliacaoExecucao, Tarefa, WebhookEvento
from app.pedidos.assinatura import assinar
from app.reconciliacao import servico as reconciliacao

# --- juiz 8: um cálculo atrasado não pode deixar a loja com estoque a mais ------------


def _put(sku, corpo):
    import json

    bruto = json.dumps(corpo).encode()
    cab = assinar(
        get_settings().loja_webhook_secret,
        bruto,
        contexto=f"hub->loja PUT /api/produtos/{sku}",
        prefixo="X-Hub",
    )
    cab["Content-Type"] = "application/json"
    return TestClient(loja_app).put(f"/api/produtos/{sku}", content=bruto, headers=cab)


def test_venda_confirmada_depois_do_calculo_e_descontada(session):
    with Session(get_engine()) as s:
        s.add(LojaProduto(sku="X", nome="X", preco=Decimal(10), estoque=10))
        s.flush()
        calculado_em = s.scalar(select(func.now()))
        s.commit()
    # A venda de 2 é confirmada pelo hub DEPOIS de o hub ter feito a conta.
    with Session(get_engine()) as s:
        p = LojaPedido(
            cliente_nome="Ana",
            total=Decimal(20),
            envio_hub="enviado",
            confirmado_hub_em=calculado_em + timedelta(seconds=1),
        )
        p.itens.append(LojaPedidoItem(sku="X", nome="X", quantidade=2, preco=Decimal(10)))
        s.add(p)
        s.commit()
    # O hub manda 10 (a conta dele não conhecia a venda). A loja tem de ficar com 8, não 10.
    r = _put("X", {"disponivel_erp": 10, "calculado_em": calculado_em.isoformat()})
    assert r.status_code == 200 and r.json()["estoque"] == 8


def test_venda_confirmada_antes_do_calculo_nao_e_descontada_de_novo(session):
    with Session(get_engine()) as s:
        s.add(LojaProduto(sku="Y", nome="Y", preco=Decimal(10), estoque=10))
        p = LojaPedido(
            cliente_nome="Ana",
            total=Decimal(20),
            envio_hub="enviado",
            confirmado_hub_em=datetime.now(UTC) - timedelta(minutes=1),
        )
        p.itens.append(LojaPedidoItem(sku="Y", nome="Y", quantidade=2, preco=Decimal(10)))
        s.add(p)
        s.commit()
    r = _put("Y", {"disponivel_erp": 8, "calculado_em": datetime.now(UTC).isoformat()})
    assert r.json()["estoque"] == 8


def test_recalculo_le_as_reservas_antes_do_saldo(session, monkeypatch):
    from app.estoque import sincronizacao
    from tests.ajuda_fila import ErpFalso, LojaFalsa

    ordem = []
    erp, loja = ErpFalso(), LojaFalsa()
    original_saldos = erp.obter_saldos
    monkeypatch.setattr(
        erp, "obter_saldos", lambda ids: ordem.append("saldo") or original_saldos(ids)
    )
    original_reservas = sincronizacao.reservas_do_sku
    monkeypatch.setattr(
        sincronizacao,
        "reservas_do_sku",
        lambda *a, **k: ordem.append("reservas") or original_reservas(*a, **k),
    )
    with Session(get_engine()) as s:
        sincronizacao.recalcular_estoque(s, erp, loja, "TESTE-CAM-P")
    assert ordem == ["reservas", "saldo"]


# --- juiz 12: a situação da rodada 1 não pode contar tarefas da rodada 10 -----------


def test_rodada_1_nao_conta_tarefas_da_rodada_10(session):
    with Session(get_engine()) as s:
        for _ in range(10):
            reconciliacao.iniciar_manual(s, "teste")
        s.commit()
        s.execute(
            update(Tarefa).where(Tarefa.chave == "reconciliacao:1").values(status="concluida")
        )
        s.commit()
        rodada_1 = s.get(ReconciliacaoExecucao, 1)
        assert reconciliacao.resumo(s, rodada_1)["situacao"] == "concluida"


# --- juízes 6 e 7: retenção -----------------------------------------------------------


def test_retencao_apaga_so_o_rastro_operacional_antigo(session):
    agora = datetime.now(UTC)
    velho = agora - timedelta(days=40)
    with Session(get_engine()) as s:
        for status in ("concluida", "morta", "pendente"):
            fila.enfileirar(s, "recalcular_estoque", chave=f"k:{status}")
        s.flush()
        s.execute(update(Tarefa).where(Tarefa.chave == "k:concluida").values(status="concluida"))
        s.execute(update(Tarefa).where(Tarefa.chave == "k:morta").values(status="morta"))
        s.execute(update(Tarefa).values(atualizado_em=velho))  # por último: o onupdate renova
        for i, status in enumerate(("processado", "enfileirado")):
            s.add(
                WebhookEvento(
                    provider="bling",
                    company_id="c",
                    event_id=f"e{i}",
                    evento="stock.updated",
                    payload={},
                    status=status,
                    recebido_em=velho,
                )
            )
        s.commit()
        assert retencao.limpar(s, agora) == {"tarefas": 1, "avisos": 1}
        s.commit()
        assert sorted(t.status for t in s.scalars(select(Tarefa))) == ["morta", "pendente"]


# --- juiz 6: /saude com o banco fora responde 503, não 500 ----------------------------


def test_saude_com_banco_fora_responde_503(monkeypatch):
    from app.painel import dados

    def cai(_s):
        raise OperationalError("SELECT 1", {}, Exception("banco fora"))

    monkeypatch.setattr(dados, "visao_geral", cai)
    r = TestClient(app).get("/saude")
    assert r.status_code == 503 and r.json() == {"nivel": "problema", "banco": "inacessivel"}
