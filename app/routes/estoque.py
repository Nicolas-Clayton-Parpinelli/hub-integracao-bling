"""Estado da sincronização de estoque e ressincronização total."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.canal.loja import CanalError, criar_loja_client
from app.db import get_session
from app.estoque.chaves import TAREFA_RECALCULAR_ESTOQUE, chave_estoque_sku
from app.fila import fila
from app.models import EstoqueSincronizado
from app.routes.fila import Admin

router = APIRouter(prefix="/estoque", tags=["estoque"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("")
def listar(session: SessionDep, _: Admin):
    return [
        {
            "sku": e.sku,
            "saldo_erp": str(e.saldo_erp) if e.saldo_erp is not None else None,
            "reservas": str(e.reservas),
            "disponivel": e.disponivel,
            "situacao": e.situacao,
            "detalhe": e.detalhe,
            "atualizado_em": e.atualizado_em.isoformat(),
        }
        for e in session.scalars(select(EstoqueSincronizado).order_by(EstoqueSincronizado.sku))
    ]


@router.post("/ressincronizar")
def ressincronizar(session: SessionDep, _: Admin):
    """Enfileira o recálculo de todos os SKUs da loja (sem trava: vale o ERP, exceto onde a
    reconciliação espera aprovação)."""
    try:
        skus = criar_loja_client().listar_skus()
    except CanalError as exc:
        raise HTTPException(502, f"Não consegui listar os produtos da loja: {exc}") from exc
    novos = sum(
        fila.enfileirar(session, TAREFA_RECALCULAR_ESTOQUE, chave=chave_estoque_sku(sku))
        is not None
        for sku in skus
    )
    session.commit()
    return {"skus": len(skus), "enfileirados": novos, "ja_na_fila": len(skus) - novos}
