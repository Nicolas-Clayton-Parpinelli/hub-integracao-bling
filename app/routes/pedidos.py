"""Entrada de pedidos da loja (webhook) e consulta de pedidos."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine, get_session
from app.models import Pedido
from app.pedidos import assinatura, servico
from app.pedidos.schemas import PedidoLoja
from app.routes.fila import Admin

router = APIRouter(tags=["pedidos"])
SessionDep = Annotated[Session, Depends(get_session)]


def _receber_da_loja(corpo: bytes, timestamp: str, assinatura_: str) -> JSONResponse:
    """Parte síncrona (banco), numa thread: não trava o laço de eventos."""
    segredo = get_settings().loja_webhook_secret
    if not segredo:
        raise HTTPException(503, "LOJA_WEBHOOK_SECRET não configurado no hub")
    if not assinatura.verificar(segredo, corpo, timestamp, assinatura_):
        raise HTTPException(401, "Assinatura inválida ou vencida")
    try:
        dados = PedidoLoja.model_validate_json(corpo)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False, include_input=False)) from exc

    # Grava o pedido e a tarefa na mesma transação e responde na hora. Quem fala com o
    # ERP é o worker: se o Bling estiver lento ou fora do ar, a loja não fica esperando.
    with Session(get_engine()) as session:
        pedido, novo = servico.registrar_pedido_da_loja(session, dados)
        session.commit()
        if not novo:
            return JSONResponse(
                {"pedido_id": pedido.id, "status": pedido.status, "duplicado": True}
            )
        return JSONResponse({"pedido_id": pedido.id, "status": pedido.status}, status_code=202)


@router.post("/webhooks/loja/pedidos")
async def receber_pedido_da_loja(
    request: Request,
    x_loja_timestamp: Annotated[str, Header()] = "",
    x_loja_assinatura: Annotated[str, Header()] = "",
):
    corpo = await request.body()
    return await run_in_threadpool(_receber_da_loja, corpo, x_loja_timestamp, x_loja_assinatura)


def _resumo(p: Pedido) -> dict:
    return {
        "id": p.id,
        "origem": p.origem,
        "id_externo": p.id_externo,
        "status": p.status,
        "total": str(p.total),
        "erp_pedido_id": p.erp_pedido_id,
        "ultimo_erro": p.ultimo_erro,
        "criado_em": p.criado_em.isoformat(),
    }


class CancelamentoLoja(BaseModel):
    id_externo: str = Field(min_length=1, max_length=60)


def _cancelar_da_loja(corpo: bytes, timestamp: str, assinatura_: str) -> JSONResponse:
    segredo = get_settings().loja_webhook_secret
    if not segredo:
        raise HTTPException(503, "LOJA_WEBHOOK_SECRET não configurado no hub")
    # Contexto próprio: uma assinatura de pedido novo não vale como cancelamento.
    if not assinatura.verificar(
        segredo, corpo, timestamp, assinatura_, contexto="loja->hub cancelamento"
    ):
        raise HTTPException(401, "Assinatura inválida ou vencida")
    try:
        dados = CancelamentoLoja.model_validate_json(corpo)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False, include_input=False)) from exc
    with Session(get_engine()) as session:
        try:
            pedido, novo = servico.cancelar_pedido_da_loja(session, dados.id_externo)
        except servico.PedidoNaoEncontrado as exc:
            raise HTTPException(404, "Pedido não encontrado no hub") from exc
        session.commit()
        return JSONResponse(
            {"pedido_id": pedido.id, "status": "cancelado", "duplicado": not novo},
            status_code=202 if novo else 200,
        )


@router.post("/webhooks/loja/pedidos/cancelamentos")
async def receber_cancelamento_da_loja(
    request: Request,
    x_loja_timestamp: Annotated[str, Header()] = "",
    x_loja_assinatura: Annotated[str, Header()] = "",
):
    corpo = await request.body()
    return await run_in_threadpool(_cancelar_da_loja, corpo, x_loja_timestamp, x_loja_assinatura)


# Nome, e-mail e documento do cliente: só com o token de administrador.
@router.get("/pedidos")
def listar_pedidos(session: SessionDep, _: Admin, limite: int = 50):
    pedidos = session.scalars(select(Pedido).order_by(Pedido.id.desc()).limit(min(limite, 200)))
    return [_resumo(p) for p in pedidos]


@router.get("/pedidos/{pedido_id}")
def obter_pedido(pedido_id: int, session: SessionDep, _: Admin):
    p = session.get(Pedido, pedido_id)
    if p is None:
        raise HTTPException(404, "Pedido não encontrado")
    return {
        **_resumo(p),
        "itens": p.itens,
        "eventos": [
            {"tipo": e.tipo, "detalhe": e.detalhe, "em": e.criado_em.isoformat()} for e in p.eventos
        ],
    }
