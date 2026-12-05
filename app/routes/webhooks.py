from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import WebhookEvento
from app.webhooks import recebimento

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.post("/{provider}")
async def receber_do_erp(provider: str, request: Request, session: SessionDep):
    """Avisos do Bling (real em /webhooks/bling, simulador em /webhooks/bling-falso).
    Só grava e enfileira: responde em milissegundos, longe do limite de 5 s do Bling."""
    if provider not in recebimento.PROVIDERS:
        raise HTTPException(404, "Provider desconhecido")
    segredo = recebimento.segredo_do_provider(provider)
    if not segredo:
        raise HTTPException(503, "Client secret do provider não configurado")
    corpo = await request.body()  # bytes crus: a assinatura é sobre eles
    cabecalho = request.headers.get(recebimento.CABECALHO_ASSINATURA, "")
    if not recebimento.assinatura_valida(segredo, corpo, cabecalho):
        raise HTTPException(401, "Assinatura inválida")
    resultado = recebimento.registrar(session, provider, corpo)
    session.commit()
    return {"evento_id": resultado.evento_id, "novo": resultado.novo, "status": resultado.status}


@router.get("/resumo")
def resumo(session: SessionDep):
    return recebimento.resumo(session)


@router.get("/eventos")
def eventos(session: SessionDep, limite: int = 50):
    linhas = session.scalars(
        select(WebhookEvento).order_by(WebhookEvento.id.desc()).limit(min(limite, 200))
    )
    return [
        {
            "id": e.id,
            "provider": e.provider,
            "evento": e.evento,
            "event_id": e.event_id,
            "status": e.status,
            "chave": e.chave,
            "duplicatas": e.duplicatas,
            "detalhe": e.detalhe,
            "recebido_em": e.recebido_em.isoformat(),
        }
        for e in linhas
    ]
