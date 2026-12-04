"""Entrada de pedidos da loja (webhook) e consulta de pedidos."""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.erp.factory import criar_erp_client
from app.models import Pedido
from app.pedidos import assinatura, servico
from app.pedidos.schemas import PedidoLoja

router = APIRouter(tags=["pedidos"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.post("/webhooks/loja/pedidos")
async def receber_pedido_da_loja(
    request: Request,
    session: SessionDep,
    x_loja_timestamp: Annotated[str, Header()] = "",
    x_loja_assinatura: Annotated[str, Header()] = "",
):
    segredo = get_settings().loja_webhook_secret
    if not segredo:
        raise HTTPException(503, "LOJA_WEBHOOK_SECRET não configurado no hub")
    corpo = await request.body()
    if not assinatura.verificar(segredo, corpo, x_loja_timestamp, x_loja_assinatura):
        raise HTTPException(401, "Assinatura inválida ou vencida")
    try:
        dados = PedidoLoja.model_validate_json(corpo)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False, include_input=False)) from exc

    pedido, novo = servico.registrar_pedido_da_loja(session, dados)
    session.commit()
    if not novo:
        return JSONResponse({"pedido_id": pedido.id, "status": pedido.status, "duplicado": True})

    # Etapa 3: envio na hora. Etapa 4: vira uma tarefa na fila, com novas tentativas.
    servico.enviar_ao_erp(session, pedido, criar_erp_client(session))
    session.commit()
    return JSONResponse({"pedido_id": pedido.id, "status": pedido.status}, status_code=202)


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


@router.get("/pedidos")
def listar_pedidos(session: SessionDep, limite: int = 50):
    pedidos = session.scalars(select(Pedido).order_by(Pedido.id.desc()).limit(min(limite, 200)))
    return [_resumo(p) for p in pedidos]


@router.get("/pedidos/{pedido_id}")
def obter_pedido(pedido_id: int, session: SessionDep):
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
