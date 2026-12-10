"""API da loja para o hub (canal de venda): listar produtos e atualizar estoque e preço.

Toda chamada vem assinada pelo hub (HMAC com o mesmo segredo dos pedidos, mas com o
contexto "hub->loja MÉTODO ROTA": uma assinatura de um sentido não vale no outro).
"""

from datetime import datetime
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.loja.models import LojaPedido, LojaPedidoItem, LojaProduto
from app.pedidos.assinatura import verificar

router = APIRouter(prefix="/api", tags=["api da loja"])


def contexto(metodo: str, rota: str) -> str:
    return f"hub->loja {metodo} {rota}"


async def exigir_hub(
    request: Request,
    x_hub_timestamp: Annotated[str, Header()] = "",
    x_hub_assinatura: Annotated[str, Header()] = "",
) -> None:
    segredo = get_settings().loja_webhook_secret
    if not segredo:
        raise HTTPException(503, "LOJA_WEBHOOK_SECRET não configurado na loja")
    corpo = await request.body()
    # Montada em /loja (deploy de serviço único), a rota assinada pelo hub é a de dentro da loja.
    caminho = request.url.path.removeprefix(request.scope.get("root_path", ""))
    ctx = contexto(request.method, caminho)
    if not verificar(segredo, corpo, x_hub_timestamp, x_hub_assinatura, contexto=ctx):
        raise HTTPException(401, "Assinatura do hub inválida ou vencida")


Hub = Annotated[None, Depends(exigir_hub)]


class AtualizacaoProduto(BaseModel):
    # Quanto o hub calculou que pode ser vendido (saldo do ERP menos as reservas que ele conhece).
    disponivel_erp: int | None = Field(None, ge=0)
    preco: Decimal | None = Field(None, ge=0)
    # Quando o hub começou a conta. Vendas que a loja confirmou depois disso não estavam nas
    # reservas do hub: são descontadas aqui (juiz 8, etapa 10). Sem isso, um cálculo atrasado
    # podia mostrar estoque a mais até o recálculo seguinte.
    calculado_em: datetime | None = None


def _confirmados_depois(s: Session, sku: str, instante: datetime):
    return s.scalar(
        select(func.coalesce(func.sum(LojaPedidoItem.quantidade), 0))
        .join(LojaPedido, LojaPedido.id == LojaPedidoItem.pedido_id)
        .where(
            LojaPedidoItem.sku == sku,
            LojaPedido.envio_hub == "enviado",
            LojaPedido.confirmado_hub_em > instante,
        )
    )


def _pendentes_hub(s: Session, sku: str):
    """Vendas que a loja ainda não conseguiu entregar ao hub: o hub não sabe delas."""
    return s.scalar(
        select(func.coalesce(func.sum(LojaPedidoItem.quantidade), 0))
        .join(LojaPedido, LojaPedido.id == LojaPedidoItem.pedido_id)
        .where(
            LojaPedidoItem.sku == sku,
            LojaPedido.envio_hub != "enviado",
            LojaPedido.cancelado_em.is_(None),  # cancelado não chega mais ao hub nem reserva
        )
    )


def _como_dict(s: Session, p: LojaProduto) -> dict:
    # pendentes_hub deixa o hub comparar igual com igual: estoque = disponível do hub − pendentes.
    return {
        "sku": p.sku,
        "nome": p.nome,
        "preco": str(p.preco),
        "estoque": p.estoque,
        "pendentes_hub": int(_pendentes_hub(s, p.sku)),
    }


def _listar() -> list[dict]:
    with Session(get_engine()) as s:
        return [_como_dict(s, p) for p in s.scalars(select(LojaProduto).order_by(LojaProduto.sku))]


def _obter(sku: str) -> dict:
    with Session(get_engine()) as s:
        produto = s.scalars(select(LojaProduto).where(LojaProduto.sku == sku)).first()
        if produto is None:
            raise HTTPException(404, f"SKU {sku} não existe na loja")
        return _como_dict(s, produto)


def _atualizar(sku: str, dados: AtualizacaoProduto) -> dict:
    with Session(get_engine()) as s:
        produto = s.scalars(
            select(LojaProduto).where(LojaProduto.sku == sku).with_for_update()
        ).first()
        if produto is None:
            raise HTTPException(404, f"SKU {sku} não existe na loja")
        nao_confirmados = 0
        if dados.disponivel_erp is not None:
            # Com o produto travado, nenhuma compra nova entra no meio desta conta.
            nao_confirmados = _pendentes_hub(s, sku)
            if dados.calculado_em is not None:
                nao_confirmados += _confirmados_depois(s, sku, dados.calculado_em)
            produto.estoque = max(0, dados.disponivel_erp - nao_confirmados)
        if dados.preco is not None:
            produto.preco = dados.preco
        s.commit()
        return {
            "sku": produto.sku,
            "estoque": produto.estoque,
            "preco": str(produto.preco),
            "descontado_pedidos_nao_confirmados": int(nao_confirmados),
        }


@router.get("/produtos")
async def listar_produtos(_: Hub):
    return await run_in_threadpool(_listar)


@router.get("/produtos/{sku}")
async def obter_produto(sku: str, _: Hub):
    return await run_in_threadpool(_obter, sku)


@router.put("/produtos/{sku}")
async def atualizar_produto(sku: str, dados: AtualizacaoProduto, _: Hub):
    return await run_in_threadpool(_atualizar, sku, dados)
