from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine, get_session
from app.models import WebhookEvento
from app.routes.fila import Admin
from app.webhooks import recebimento

router = APIRouter(prefix="/webhooks", tags=["webhooks"])
SessionDep = Annotated[Session, Depends(get_session)]


def _receber(provider: str, corpo: bytes, cabecalho: str) -> dict:
    """Parte síncrona (banco). Roda numa thread para não travar o laço de eventos:
    senão 50 avisos simultâneos seriam atendidos um depois do outro."""
    segredo = recebimento.segredo_do_provider(provider)
    if not segredo:
        raise HTTPException(503, "Client secret do provider não configurado")
    if not recebimento.assinatura_valida(segredo, corpo, cabecalho):
        raise HTTPException(401, "Assinatura inválida")
    with Session(get_engine()) as session:
        resultado = recebimento.registrar(session, provider, corpo)
        session.commit()
    return {"evento_id": resultado.evento_id, "novo": resultado.novo, "status": resultado.status}


@router.post("/{provider}")
async def receber_do_erp(provider: str, request: Request):
    """Avisos do Bling (real em /webhooks/bling, simulador em /webhooks/bling-falso).
    Só grava e enfileira: responde em milissegundos, longe do limite de 5 s do Bling."""
    if provider not in recebimento.PROVIDERS:
        raise HTTPException(404, "Provider desconhecido")
    if provider == "bling-falso" and get_settings().erp_backend != "mock":
        # Com o Bling real, o simulador não existe: o segredo dele (padrão no repositório)
        # não pode servir para gravar avisos no banco.
        raise HTTPException(404, "Provider desconhecido")
    corpo = await request.body()  # bytes crus: a assinatura é sobre eles
    cabecalho = request.headers.get(recebimento.CABECALHO_ASSINATURA, "")
    return await run_in_threadpool(_receber, provider, corpo, cabecalho)


@router.get("/resumo")
def resumo(session: SessionDep, _: Admin):
    return recebimento.resumo(session)


@router.get("/eventos")
def eventos(session: SessionDep, _: Admin, limite: int = 50):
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
