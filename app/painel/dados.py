"""O que o painel mostra. Tudo sai do Postgres: o painel tem de abrir justamente quando o Bling
ou a loja estão fora do ar, então nenhuma consulta aqui chama o ERP ou a loja.

Cada bloco devolve um 'nivel': ok, atencao ou problema. Os limites ficam aqui, juntos, para
serem discutidos num lugar só (ADR 0007)."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.erp import bling_oauth
from app.metricas import COLUNAS_FAIXA, FAIXAS_MS
from app.models import (
    Divergencia,
    ErpToken,
    MetricaMinuto,
    Pedido,
    ReconciliacaoExecucao,
    Tarefa,
)
from app.reconciliacao import servico as reconciliacao
from app.webhooks import recebimento

# Refresh token do Bling vale 30 dias (developer.bling.com.br/aplicativos). Cada renovação do
# access token (a cada ~6 h de uso) traz um refresh novo; a idade só cresce se o hub parar.
REFRESH_VALIDADE_DIAS = 30
REFRESH_ATENCAO_DIAS = 20
REFRESH_PROBLEMA_DIAS = 27
ATRASO_FILA = timedelta(minutes=2)  # vencida e ninguém pegou: o worker parou?
TAXA_ERRO_PROBLEMA = 0.05
# Poucas chamadas fazem uma falha virar "50%": problema só com um mínimo de falhas de verdade.
FALHAS_MINIMAS_PROBLEMA = 3


def _pior(*niveis: str) -> str:
    ordem = {"ok": 0, "atencao": 1, "problema": 2}
    return max(niveis, key=lambda n: ordem[n]) if niveis else "ok"


def conexao_erp(session: Session, agora: datetime) -> dict:
    provider = bling_oauth.provider()
    token = session.get(ErpToken, provider)
    parados = session.scalar(
        select(func.count()).select_from(Pedido).where(Pedido.status == "aguardando_login")
    )
    if token is None:
        return {
            "provider": provider,
            "conectado": False,
            "pedidos_aguardando_login": parados,
            "nivel": "problema",
            "motivo": "Sem conexão com o Bling: entre em /bling/login",
        }
    idade = agora - token.updated_at
    restante = timedelta(days=REFRESH_VALIDADE_DIAS) - idade
    nivel, motivo = "ok", ""
    if parados:
        nivel, motivo = "problema", f"{parados} pedido(s) parados esperando login no Bling"
    elif idade >= timedelta(days=REFRESH_PROBLEMA_DIAS):
        nivel, motivo = "problema", "Login do Bling vence em menos de 3 dias: entre de novo"
    elif idade >= timedelta(days=REFRESH_ATENCAO_DIAS):
        nivel, motivo = "atencao", "Login do Bling sem renovar há mais de 20 dias"
    return {
        "provider": provider,
        "conectado": True,
        "access_expira_em": token.expires_at,
        "access_vencido": token.expires_at <= agora,
        "renovado_em": token.updated_at,
        "login_vence_em": token.updated_at + timedelta(days=REFRESH_VALIDADE_DIAS),
        "login_dias_restantes": max(0, restante.days),
        "pedidos_aguardando_login": parados,
        "nivel": nivel,
        "motivo": motivo,
    }


def fila(session: Session, agora: datetime) -> dict:
    """Pendente não é tudo igual: esperando nova tentativa é normal (caos, 429); vencida há
    minutos sem ninguém pegar é que indica worker parado."""
    pendente = Tarefa.status == "pendente"
    linha = session.execute(
        select(
            func.count().filter(pendente, Tarefa.proxima_execucao <= agora).label("prontas"),
            func.count()
            .filter(pendente, Tarefa.proxima_execucao <= agora - ATRASO_FILA)
            .label("atrasadas"),
            func.count().filter(pendente, Tarefa.proxima_execucao > agora).label("esperando"),
            func.count().filter(Tarefa.status == "executando").label("executando"),
            func.count().filter(Tarefa.status == "morta").label("mortas"),
            func.count().filter(Tarefa.status == "concluida").label("concluidas"),
            func.min(Tarefa.proxima_execucao).filter(pendente, Tarefa.proxima_execucao <= agora),
        )
    ).one()
    nivel, motivo = "ok", ""
    if linha.atrasadas:
        nivel, motivo = "problema", f"{linha.atrasadas} tarefa(s) vencidas há mais de 2 min"
    elif linha.mortas:
        nivel, motivo = "atencao", f"{linha.mortas} tarefa(s) na fila de mortos"
    return {
        "prontas": linha.prontas,
        "atrasadas": linha.atrasadas,
        "esperando_nova_tentativa": linha.esperando,
        "executando": linha.executando,
        "mortas": linha.mortas,
        "concluidas": linha.concluidas,
        "mais_antiga_pronta_ha_s": (
            int((agora - linha[6]).total_seconds()) if linha[6] is not None else None
        ),
        "nivel": nivel,
        "motivo": motivo,
    }


def avisos(session: Session) -> dict:
    dados = recebimento.resumo(session)
    invalidos = dados["por_status"].get("invalido", 0)
    dados["nivel"] = "atencao" if invalidos else "ok"
    dados["motivo"] = f"{invalidos} aviso(s) fora do formato" if invalidos else ""
    return dados


def reconciliacao_resumo(session: Session) -> dict:
    ultima = session.scalars(
        select(ReconciliacaoExecucao).order_by(ReconciliacaoExecucao.id.desc()).limit(1)
    ).first()
    pendentes = session.scalar(
        select(func.count()).select_from(Divergencia).where(Divergencia.acao == "pendente")
    )
    nivel = "atencao" if pendentes else "ok"
    if ultima is not None and reconciliacao.resumo(session, ultima)["situacao"] == "incompleta":
        nivel = "problema"
    return {
        "ultima": reconciliacao.resumo(session, ultima) if ultima else None,
        "pendentes": pendentes,
        "nivel": nivel,
        "motivo": f"{pendentes} divergência(s) esperando decisão" if pendentes else "",
    }


def _p95(faixas: list[int]) -> str:
    total = sum(faixas)
    if not total:
        return "—"
    acumulado = 0
    for limite, qtd in zip([*FAIXAS_MS, None], faixas, strict=True):
        acumulado += qtd
        if acumulado >= 0.95 * total:
            return f"≤ {limite} ms" if limite else f"> {FAIXAS_MS[-1]} ms"
    return "—"


def endpoints(session: Session, agora: datetime, minutos: int = 60) -> list[dict]:
    m = MetricaMinuto
    desde = agora - timedelta(minutes=minutos)

    def soma_se(cond):
        return func.coalesce(func.sum(case((cond, m.qtd), else_=0)), 0)

    linhas = session.execute(
        select(
            m.origem,
            m.endpoint,
            func.sum(m.qtd).label("total"),
            soma_se(m.status == 429).label("limite"),
            soma_se(m.status >= 500).label("erro_5xx"),
            soma_se(m.status == 0).label("sem_resposta"),
            soma_se((m.status >= 400) & (m.status < 500) & (m.status != 429)).label("erro_4xx"),
            func.sum(m.soma_ms).label("soma_ms"),
            func.max(m.max_ms).label("max_ms"),
            *[cast(func.sum(getattr(m, c)), Integer).label(c) for c in COLUNAS_FAIXA],
        )
        .where(m.minuto >= desde)
        .group_by(m.origem, m.endpoint)
        .order_by(m.origem, m.endpoint)
    ).all()
    saida = []
    for r in linhas:
        falhas = r.erro_5xx + r.sem_resposta
        taxa = falhas / r.total if r.total else 0
        if falhas >= FALHAS_MINIMAS_PROBLEMA and taxa > TAXA_ERRO_PROBLEMA:
            nivel = "problema"
            motivo = f"{falhas} falhas (5xx ou sem resposta) em {r.total} chamadas"
        elif falhas:
            nivel = "atencao"
            motivo = f"{falhas} falha(s): poucas para ser problema"
        elif r.limite:
            nivel = "atencao"
            motivo = f"{r.limite} resposta(s) 429 (limite): a fila espera e tenta de novo"
        else:
            nivel, motivo = "ok", "sem falhas"
        saida.append(
            {
                "origem": r.origem,
                "endpoint": r.endpoint,
                "total": r.total,
                "erro_4xx": r.erro_4xx,
                "limite_429": r.limite,
                "erro_5xx": r.erro_5xx,
                "sem_resposta": r.sem_resposta,
                "taxa_falha": round(taxa * 100, 1),
                "taxa_falha_texto": f"{taxa * 100:.1f}".replace(".", ",") + "%",
                "motivo": motivo,
                "media_ms": round(r.soma_ms / r.total) if r.total else 0,
                "p95": _p95([getattr(r, c) for c in COLUNAS_FAIXA]),
                "max_ms": round(r.max_ms or 0),
                "nivel": nivel,
            }
        )
    return saida


def serie_erp(session: Session, agora: datetime, minutos: int = 30) -> list[dict]:
    """Chamadas ao ERP por minuto, separando ok, 429 e falha: é o gráfico do teste de caos."""
    m = MetricaMinuto
    inicio = agora.replace(second=0, microsecond=0) - timedelta(minutes=minutos - 1)
    origem_erp = get_settings().erp().provider
    linhas = session.execute(
        select(
            m.minuto,
            func.sum(case((m.status.between(200, 399), m.qtd), else_=0)),
            func.sum(case((m.status == 429, m.qtd), else_=0)),
            func.sum(case(((m.status >= 500) | (m.status == 0), m.qtd), else_=0)),
        )
        .where(m.origem == origem_erp, m.minuto >= inicio)
        .group_by(m.minuto)
    ).all()
    por_minuto = {r[0]: (int(r[1]), int(r[2]), int(r[3])) for r in linhas}
    serie = []
    for i in range(minutos):
        minuto = inicio + timedelta(minutes=i)
        ok, limite, falha = por_minuto.get(minuto, (0, 0, 0))
        serie.append(
            {
                "minuto": minuto,
                "ok": ok,
                "limite": limite,
                "falha": falha,
                "total": ok + limite + falha,
            }
        )
    return serie


def visao_geral(session: Session, agora: datetime | None = None) -> dict:
    agora = agora or datetime.now(UTC)
    blocos = {
        "erp": conexao_erp(session, agora),
        "fila": fila(session, agora),
        "avisos": avisos(session),
        "reconciliacao": reconciliacao_resumo(session),
    }
    lista = endpoints(session, agora)
    blocos["endpoints_nivel"] = _pior(*(e["nivel"] for e in lista))
    com_falha = [e for e in lista if e["nivel"] == "problema"]
    blocos["endpoints_motivo"] = (
        f"{len(com_falha)} endpoint(s) com 3 ou mais falhas e mais de 5% na última hora"
        if com_falha
        else ""
    )
    return {
        "agora": agora,
        "nivel": _pior(
            *(b["nivel"] for b in blocos.values() if isinstance(b, dict)), blocos["endpoints_nivel"]
        ),
        **blocos,
        "endpoints": lista,
        "serie_erp": serie_erp(session, agora),
        "modo": get_settings().erp_backend,
    }
