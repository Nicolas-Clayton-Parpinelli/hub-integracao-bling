"""Reconciliação diária: baixa sozinha, sobe só com aprovação, e a trava aguenta os recálculos."""

from datetime import datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.estoque.chaves import TAREFA_RECALCULAR_ESTOQUE, chave_estoque_sku
from app.fila import fila, worker
from app.models import Divergencia, ReconciliacaoExecucao
from app.reconciliacao import servico
from tests.ajuda_fila import ErpFalso, client, drenar, enviar_webhook

CANECA, CAMISETA, BONE = "TESTE-CANECA", "TESTE-CAM-P", "TESTE-BONE"
ADMIN = {"X-Admin-Token": "admin-teste"}


@pytest.fixture
def erp(monkeypatch, loja_falsa):
    falso = ErpFalso()
    falso.catalogo[BONE] = 503
    falso.saldos = {501: Decimal(25), 502: Decimal(12), 503: Decimal(0)}
    monkeypatch.setattr(worker, "criar_erp_client", lambda sessao: falso)
    monkeypatch.setattr(get_settings(), "admin_token", "admin-teste")
    # Ponto de partida: tudo sincronizado uma vez (é o que o hub teria feito antes).
    client.post("/estoque/ressincronizar", headers=ADMIN)
    drenar()
    assert loja_falsa.estoque == {CAMISETA: 12, CANECA: 25, BONE: 0}
    return falso


def rodar(nome="Nicolas"):
    r = client.post("/reconciliacao", json={"nome": nome}, headers=ADMIN)
    assert r.status_code == 202
    drenar()
    return client.get(f"/reconciliacao/{r.json()['id']}", headers=ADMIN).json()


def achado(relatorio, sku, campo):
    for d in relatorio["divergencias"]:
        if d["sku"] == sku and d["campo"] == campo:
            return d
    return None


def compra(numero, camisetas):
    itens = [{"sku": CAMISETA, "descricao": "C", "quantidade": camisetas, "preco_unitario": "1"}]
    enviar_webhook({"id_externo": numero, "cliente": {"nome": "Ana"}, "itens": itens})


# --- o caminho feliz e a regra --------------------------------------------------------


def test_tudo_igual_nao_gera_divergencia(session, erp, loja_falsa):
    rel = rodar()
    assert rel["situacao"] == "concluida" and rel["skus"] == 3
    assert rel["divergencias"] == []


def test_loja_com_mais_estoque_e_corrigida_sozinha(session, erp, loja_falsa):
    loja_falsa.estoque[CANECA] = 40  # alguém mexeu na loja por fora: venderia o que não tem
    rel = rodar()
    d = achado(rel, CANECA, "estoque")
    assert d["acao"] == "corrigido" and d["origem_provavel"] == "loja_alterada_por_fora"
    assert (d["valor_loja"], d["valor_esperado"]) == ("40", "25")
    assert loja_falsa.estoque[CANECA] == 25


def test_estoque_que_subiu_no_erp_sem_aviso_espera_aprovacao(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)  # entrada de mercadoria no Bling sem aviso (localhost)
    rel = rodar()
    d = achado(rel, CAMISETA, "estoque")
    assert d["acao"] == "pendente" and d["origem_provavel"] == "erp_mudou_sem_aviso"
    assert loja_falsa.estoque[CAMISETA] == 12  # nada subiu sozinho
    assert [p["id"] for p in client.get("/reconciliacao/pendentes", headers=ADMIN).json()] == [
        d["id"]
    ]

    r = client.post(
        f"/reconciliacao/divergencias/{d['id']}/aprovar", json={"nome": "Nicolas"}, headers=ADMIN
    )
    assert r.status_code == 200
    assert r.json()["acao"] == "aprovado" and r.json()["decidido_por"] == "Nicolas"
    assert r.json()["decidido_em"]
    drenar()
    assert loja_falsa.estoque[CAMISETA] == 20


def test_aprovacao_recalcula_na_hora_em_vez_de_usar_o_valor_velho(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    d = achado(rodar(), CAMISETA, "estoque")
    erp.saldos[502] = Decimal(18)  # vendeu no balcão entre a rodada e a aprovação
    client.post(
        f"/reconciliacao/divergencias/{d['id']}/aprovar", json={"nome": "Nicolas"}, headers=ADMIN
    )
    drenar()
    assert loja_falsa.estoque[CAMISETA] == 18


def test_rejeitar_deixa_a_loja_como_esta(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    d = achado(rodar(), CAMISETA, "estoque")
    r = client.post(
        f"/reconciliacao/divergencias/{d['id']}/rejeitar", json={"nome": "Ana"}, headers=ADMIN
    )
    assert r.json()["acao"] == "rejeitado" and r.json()["decidido_por"] == "Ana"
    drenar()
    assert loja_falsa.estoque[CAMISETA] == 12


def test_compara_igual_com_igual_quando_a_loja_tem_venda_nao_entregue(session, erp, loja_falsa):
    # A loja vendeu 2 que o hub ainda não recebeu: mostra 10, e isso está certo.
    loja_falsa.pendentes[CAMISETA] = 2
    loja_falsa.estoque[CAMISETA] = 10
    assert achado(rodar(), CAMISETA, "estoque") is None


# --- a trava: o recálculo de rotina não fura a aprovação ----------------------------


def test_compra_durante_a_pendencia_nao_sobe_a_loja(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    rodar()
    compra("LOJA-000001", camisetas=1)  # enfileira recalcular_estoque da camiseta
    loja_falsa.estoque[CAMISETA] = 11  # a loja real baixa a própria vitrine na compra
    drenar()
    # Sem a trava, a conta daria 20 − 1 = 19. Com ela, a loja só pode descer: 12 − 1 = 11.
    assert loja_falsa.estoque[CAMISETA] == 11
    with Session(get_engine()) as s:
        from app.models import EstoqueSincronizado

        assert s.get(EstoqueSincronizado, CAMISETA).situacao == "aguardando_aprovacao"


def test_com_pendencia_o_recalculo_ainda_pode_baixar(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    rodar()
    erp.saldos[502] = Decimal(5)  # agora o ERP tem menos do que a loja mostra
    client.post("/estoque/ressincronizar", headers=ADMIN)
    drenar()
    assert loja_falsa.estoque[CAMISETA] == 5


def test_preco_diferente_espera_aprovacao_e_a_trava_segura_o_aviso(session, erp, loja_falsa):
    erp.precos[CANECA] = Decimal("39.9")
    d = achado(rodar(), CANECA, "preco")
    assert (d["acao"], d["valor_loja"], d["valor_esperado"]) == ("pendente", "10.00", "39.90")
    assert CANECA not in loja_falsa.precos or loja_falsa.precos[CANECA] != Decimal("39.9")

    from app.estoque import sincronizacao

    with Session(get_engine()) as s:
        detalhe = sincronizacao.recalcular_preco(s, erp, loja_falsa, 501)
    assert "esperando aprovação" in detalhe
    assert loja_falsa.precos.get(CANECA) != Decimal("39.9")

    client.post(
        f"/reconciliacao/divergencias/{d['id']}/aprovar", json={"nome": "Nicolas"}, headers=ADMIN
    )
    drenar()
    assert loja_falsa.precos[CANECA] == Decimal("39.9")


def test_preco_com_zero_a_mais_nao_e_divergencia(session, erp, loja_falsa):
    erp.precos[CANECA] = Decimal("34.5")
    loja_falsa.precos[CANECA] = "34.50"
    assert achado(rodar(), CANECA, "preco") is None


# --- idempotência e decisões --------------------------------------------------------


def test_aprovar_duas_vezes_da_409(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    d = achado(rodar(), CAMISETA, "estoque")
    url = f"/reconciliacao/divergencias/{d['id']}/aprovar"
    assert client.post(url, json={"nome": "A"}, headers=ADMIN).status_code == 200
    r = client.post(url, json={"nome": "B"}, headers=ADMIN)
    assert r.status_code == 409
    assert (
        client.get(f"/reconciliacao/{d['execucao_id']}", headers=ADMIN).json()["divergencias"][0][
            "decidido_por"
        ]
        == "A"
    )


def test_decidir_exige_token_e_nome(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    d = achado(rodar(), CAMISETA, "estoque")
    url = f"/reconciliacao/divergencias/{d['id']}/aprovar"
    assert client.post(url, json={"nome": "A"}).status_code == 401
    assert client.post(url, json={"nome": ""}, headers=ADMIN).status_code == 422
    assert client.post("/reconciliacao", json={"nome": "A"}).status_code == 401


def test_aprovar_resolve_as_pendencias_de_rodadas_anteriores(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    primeira = achado(rodar(), CAMISETA, "estoque")
    segunda = achado(rodar(), CAMISETA, "estoque")
    assert primeira["id"] != segunda["id"]
    client.post(
        f"/reconciliacao/divergencias/{segunda['id']}/aprovar", json={"nome": "N"}, headers=ADMIN
    )
    assert client.get("/reconciliacao/pendentes", headers=ADMIN).json() == []
    drenar()
    assert loja_falsa.estoque[CAMISETA] == 20


def test_pendencia_que_some_sozinha_vira_resolvida(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    d = achado(rodar(), CAMISETA, "estoque")
    erp.saldos[502] = Decimal(12)  # o lançamento no Bling foi desfeito
    rodar()
    rel = client.get(f"/reconciliacao/{d['execucao_id']}", headers=ADMIN).json()
    assert achado(rel, CAMISETA, "estoque")["acao"] == "resolvido"


def test_tarefa_repetida_nao_duplica_divergencia(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    with Session(get_engine()) as s:
        execucao = servico.iniciar_manual(s, "teste")
        s.commit()
        for _ in range(2):  # retentativa depois de um lease vencido, por exemplo
            servico.reconciliar_sku(s, erp, loja_falsa, execucao.id, CAMISETA)
            s.commit()
        total = s.scalar(select(func.count()).select_from(Divergencia))
    assert total == 1


def test_recalculo_na_fila_nao_vira_falso_alarme(session, erp, loja_falsa):
    erp.saldos[502] = Decimal(20)
    with Session(get_engine()) as s:
        fila.enfileirar(s, TAREFA_RECALCULAR_ESTOQUE, chave=chave_estoque_sku(CAMISETA))
        execucao = servico.iniciar_manual(s, "teste")
        s.commit()
        achados = servico.reconciliar_sku(s, erp, loja_falsa, execucao.id, CAMISETA)
    assert [a.acao for a in achados if a.campo == "estoque"] == ["em_andamento"]


def test_sku_so_de_um_lado_so_informa(session, erp, loja_falsa):
    erp.catalogo["SO-NO-ERP"] = 777
    loja_falsa.skus.append("SO-NA-LOJA")
    rel = rodar()
    assert achado(rel, "SO-NO-ERP", "cadastro")["detalhe"] == "SKU existe só na ERP"
    assert achado(rel, "SO-NA-LOJA", "cadastro")["detalhe"] == "SKU existe só na loja"
    assert rel["skus"] == 5


# --- agendamento ----------------------------------------------------------------------


def _quando(hora):
    return datetime(2026, 12, 10, hora, 30, tzinfo=servico.FUSO)


def test_agendamento_uma_vez_por_dia_depois_da_hora(session, erp, monkeypatch):
    monkeypatch.setattr(get_settings(), "reconciliacao_hora", 3)
    with Session(get_engine()) as s:
        assert servico.agendar_se_for_hora(s, _quando(2)) is None
        primeiro = servico.agendar_se_for_hora(s, _quando(3))
        assert primeiro is not None
        assert servico.agendar_se_for_hora(s, _quando(15)) is None  # reinício do worker
        s.commit()
        assert s.scalar(select(func.count()).select_from(ReconciliacaoExecucao)) == 1


def test_agendamento_desligado(session, erp, monkeypatch):
    monkeypatch.setattr(get_settings(), "reconciliacao_hora", -1)
    with Session(get_engine()) as s:
        assert servico.agendar_se_for_hora(s, _quando(23)) is None


def test_meia_noite_no_brasil_ainda_e_o_dia_anterior_em_utc(session, erp, monkeypatch):
    monkeypatch.setattr(get_settings(), "reconciliacao_hora", 3)
    # 04:00 UTC do dia 11 = 01:00 em São Paulo: ainda não é hora.
    utc = datetime.fromisoformat("2026-12-11T04:00:00+00:00")
    with Session(get_engine()) as s:
        assert servico.agendar_se_for_hora(s, utc) is None
