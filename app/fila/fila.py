"""Operações da fila: enfileirar, reivindicar (com lease), concluir, falhar, reprocessar.

Por que lease e não uma transação aberta durante a tarefa: a tarefa chama o ERP, e a
renovação do token faz commit no meio do caminho. Uma transação longa seria encerrada
ali, a trava sumiria e outro worker pegaria a mesma tarefa. Com lease, a reivindicação
é uma transação curta e o resultado é gravado em outra. Ver ADR 0002.
"""

import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Tarefa

_sorteio = random.Random()


@dataclass(frozen=True)
class Reivindicada:
    id: int
    tipo: str
    pedido_id: int | None
    tentativa: int
    execucao: int
    chave: str | None = None  # token de fencing: só quem tem a execução atual grava o resultado


def enfileirar(
    session: Session, tipo: str, pedido_id: int | None = None, chave: str | None = None
) -> Tarefa | None:
    """Cria a tarefa na transação de quem chamou (o pedido e a tarefa entram juntos).

    Devolve None se já existir uma tarefa equivalente:
    - por pedido: uma ativa (pendente ou executando) para o mesmo pedido;
    - por chave (ex.: 'estoque:7'): uma PENDENTE com a mesma chave. Se a outra já estiver
      executando, cria uma nova, porque a releitura em andamento pode não ver esta mudança."""
    tarefa = Tarefa(tipo=tipo, pedido_id=pedido_id, chave=chave, status="pendente")
    try:
        with session.begin_nested():
            session.add(tarefa)
            session.flush()
    except IntegrityError:
        return None
    return tarefa


def calcular_espera(tentativa: int, tipo_erro: str, sorteio: random.Random = _sorteio) -> float:
    """Espera exponencial com 'equal jitter': metade fixa, metade sorteada.

    O sorteio evita que vários pedidos que falharam juntos voltem todos no mesmo segundo
    (efeito manada) e derrubem a API de novo."""
    s = get_settings()
    teto = min(s.fila_teto_s, s.fila_base_s * 2 ** max(tentativa - 1, 0))
    espera = teto / 2 + sorteio.uniform(0, teto / 2)
    if tipo_erro == "limite":
        espera = max(espera, s.fila_piso_429_s)
    return espera


def reivindicar(session: Session) -> Reivindicada | None:
    """Pega a próxima tarefa vencida. SKIP LOCKED: dois workers nunca pegam a mesma."""
    lease = timedelta(seconds=get_settings().fila_lease_s)
    linha = session.execute(
        text(
            """
            UPDATE tarefas
               SET status = 'executando',
                   tentativas = tentativas + 1,
                   execucao = execucao + 1,
                   lease_ate = now() + :lease,
                   atualizado_em = now()
             WHERE id = (
                   SELECT id FROM tarefas
                    WHERE status = 'pendente' AND proxima_execucao <= now()
                    ORDER BY proxima_execucao, id
                    FOR UPDATE SKIP LOCKED
                    LIMIT 1)
         RETURNING id, tipo, pedido_id, tentativas, execucao, chave
            """
        ),
        {"lease": lease},
    ).first()
    session.commit()
    if linha is None:
        return None
    return Reivindicada(
        linha.id, linha.tipo, linha.pedido_id, linha.tentativas, linha.execucao, linha.chave
    )


def recolher_leases_vencidos(session: Session) -> list[int]:
    """Worker morreu no meio? Depois do lease a tarefa volta para a fila."""
    ids = session.scalars(
        update(Tarefa)
        .where(Tarefa.status == "executando", Tarefa.lease_ate < func.now())
        .values(status="pendente", lease_ate=None, ultimo_erro="lease vencido: worker parou")
        .returning(Tarefa.id)
    ).all()
    session.commit()
    return list(ids)


def _travar_se_atual(session: Session, r: Reivindicada) -> Tarefa | None:
    """Fencing: se o lease venceu e outro worker já pegou a tarefa, este resultado é ignorado."""
    return session.scalars(
        select(Tarefa)
        .where(Tarefa.id == r.id, Tarefa.status == "executando", Tarefa.execucao == r.execucao)
        .with_for_update()
    ).first()


def concluir(session: Session, r: Reivindicada) -> bool:
    tarefa = _travar_se_atual(session, r)
    if tarefa is None:
        return False
    tarefa.status, tarefa.lease_ate, tarefa.ultimo_erro = "concluida", None, None
    return True


@dataclass(frozen=True)
class Decisao:
    status: str  # "pendente" (vai tentar de novo) | "morta" | "pausada"
    espera_s: float = 0.0


def falhar(session: Session, r: Reivindicada, erro: str, tipo_erro: str) -> Decisao | None:
    """tipo_erro: 'temporario', 'limite' (429), 'permanente' ou 'login' (sem token válido)."""
    tarefa = _travar_se_atual(session, r)
    if tarefa is None:
        return None
    s = get_settings()
    tarefa.ultimo_erro, tarefa.lease_ate = erro, None

    if tipo_erro == "login":
        # Problema da conta inteira, não deste pedido: pausa sem gastar tentativa.
        tarefa.tentativas -= 1
        tarefa.status = "pendente"
        tarefa.proxima_execucao = datetime.now(UTC) + timedelta(seconds=s.fila_espera_login_s)
        return Decisao("pausada", s.fila_espera_login_s)

    if tipo_erro == "permanente" or tarefa.tentativas >= s.fila_max_tentativas:
        tarefa.status = "morta"
        return Decisao("morta")

    espera = calcular_espera(tarefa.tentativas, tipo_erro)
    tarefa.status = "pendente"
    tarefa.proxima_execucao = datetime.now(UTC) + timedelta(seconds=espera)
    return Decisao("pendente", espera)


def reprocessar(session: Session, tarefa_id: int) -> Tarefa | None:
    """Tira da fila de mortos: zera as tentativas e agenda para já."""
    tarefa = session.scalars(
        select(Tarefa).where(Tarefa.id == tarefa_id, Tarefa.status == "morta").with_for_update()
    ).first()
    if tarefa is None:
        return None
    tarefa.status, tarefa.tentativas, tarefa.ultimo_erro = "pendente", 0, None
    tarefa.proxima_execucao = datetime.now(UTC)
    return tarefa
