"""Reconciliação: rodar na hora, ver o relatório e decidir as divergências pendentes.

Rodar e decidir exigem X-Admin-Token. Quem decide se identifica no corpo; com um token só,
o nome é declarado, não comprovado (ADR 0006)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Divergencia, ReconciliacaoExecucao
from app.reconciliacao import servico
from app.routes.fila import Admin

router = APIRouter(prefix="/reconciliacao", tags=["reconciliação"])
SessionDep = Annotated[Session, Depends(get_session)]


class Quem(BaseModel):
    nome: str = Field(min_length=1, max_length=120)


@router.post("", status_code=202)
def rodar_agora(corpo: Quem, session: SessionDep, _: Admin):
    execucao = servico.iniciar_manual(session, corpo.nome)
    session.commit()
    return {"id": execucao.id, "situacao": "na_fila"}


@router.get("")
def listar(session: SessionDep, _: Admin, limite: int = 20):
    execucoes = session.scalars(
        select(ReconciliacaoExecucao).order_by(ReconciliacaoExecucao.id.desc()).limit(limite)
    )
    return [servico.resumo(session, e) for e in execucoes]


@router.get("/pendentes")
def pendentes(session: SessionDep, _: Admin):
    linhas = session.scalars(
        select(Divergencia).where(Divergencia.acao == "pendente").order_by(Divergencia.id)
    )
    return [servico.como_dict(d) for d in linhas]


@router.get("/{execucao_id}")
def relatorio(execucao_id: int, session: SessionDep, _: Admin):
    execucao = session.get(ReconciliacaoExecucao, execucao_id)
    if execucao is None:
        raise HTTPException(404, "Rodada não encontrada")
    divergencias = session.scalars(
        select(Divergencia)
        .where(Divergencia.execucao_id == execucao_id)
        .order_by(Divergencia.sku, Divergencia.campo)
    )
    return {
        **servico.resumo(session, execucao),
        "divergencias": [servico.como_dict(d) for d in divergencias],
    }


def _decidir(acao, divergencia_id: int, corpo: Quem, session: Session):
    try:
        alvo = acao(session, divergencia_id, corpo.nome)
    except servico.DecisaoInvalida as exc:
        session.rollback()
        raise HTTPException(409, str(exc)) from exc
    session.commit()
    session.refresh(alvo)
    return servico.como_dict(alvo)


@router.post("/divergencias/{divergencia_id}/aprovar")
def aprovar(divergencia_id: int, corpo: Quem, session: SessionDep, _: Admin):
    return _decidir(servico.aprovar, divergencia_id, corpo, session)


@router.post("/divergencias/{divergencia_id}/rejeitar")
def rejeitar(divergencia_id: int, corpo: Quem, session: SessionDep, _: Admin):
    return _decidir(servico.rejeitar, divergencia_id, corpo, session)
