"""Consulta da fila e reprocessamento da fila de mortos (exige X-Admin-Token)."""

import hmac
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.fila import fila
from app.models import Pedido, Tarefa
from app.pedidos import servico

router = APIRouter(prefix="/fila", tags=["fila"])
SessionDep = Annotated[Session, Depends(get_session)]


def exigir_admin(x_admin_token: Annotated[str, Header()] = "") -> None:
    esperado = get_settings().admin_token
    if not esperado:
        raise HTTPException(503, "ADMIN_TOKEN não configurado")
    if not hmac.compare_digest(x_admin_token.encode(), esperado.encode()):
        raise HTTPException(401, "Token de administrador inválido")


Admin = Annotated[None, Depends(exigir_admin)]


def _tarefa(t: Tarefa) -> dict:
    return {
        "id": t.id,
        "tipo": t.tipo,
        "pedido_id": t.pedido_id,
        "status": t.status,
        "tentativas": t.tentativas,
        "proxima_execucao": t.proxima_execucao.isoformat(),
        "ultimo_erro": t.ultimo_erro,
    }


@router.get("")
def resumo(session: SessionDep, _: Admin):
    """Tamanho da fila por situação (vai para o painel de saúde na etapa 8)."""
    contagem = dict(
        session.execute(select(Tarefa.status, func.count()).group_by(Tarefa.status)).all()
    )
    return {s: contagem.get(s, 0) for s in ("pendente", "executando", "concluida", "morta")}


@router.get("/mortas")
def mortas(session: SessionDep, _: Admin):
    tarefas = session.scalars(select(Tarefa).where(Tarefa.status == "morta").order_by(Tarefa.id))
    return [_tarefa(t) for t in tarefas]


def reprocessar_tarefa(session: Session, tarefa_id: int) -> Tarefa:
    """Usado pela API e pelo botão do painel."""
    try:
        tarefa = fila.reprocessar(session, tarefa_id)
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "Já existe uma tarefa ativa para este pedido") from exc
    if tarefa is None:
        raise HTTPException(404, "Tarefa não encontrada na fila de mortos")
    if tarefa.pedido_id and (pedido := session.get(Pedido, tarefa.pedido_id)):
        pedido.status = "na_fila"
        servico.registrar_evento(session, pedido, "reprocessado", "Tirado da fila de mortos")
    session.commit()
    return tarefa


@router.post("/tarefas/{tarefa_id}/reprocessar")
def reprocessar(tarefa_id: int, session: SessionDep, _: Admin):
    return _tarefa(reprocessar_tarefa(session, tarefa_id))
