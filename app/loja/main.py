from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine, get_session
from app.logs import silenciar_health
from app.loja import api, servico
from app.loja.models import LojaPedido, LojaProduto
from app.protecao import Protecao

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def brl(valor) -> str:
    """1234.5 -> 'R$ 1.234,50'"""
    texto = f"{valor:,.2f}"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


templates.env.filters["brl"] = brl


def _base(request: Request) -> str:
    """Prefixo onde a loja está montada: '' no compose, '/loja' no deploy de serviço único."""
    return request.scope.get("root_path", "")


SessionDep = Annotated[Session, Depends(get_session)]


@asynccontextmanager
async def ciclo_de_vida(_app=None):
    with Session(get_engine()) as session:
        servico.semear_catalogo(session)
    yield


app = FastAPI(title="Loja Exemplo", version="0.1.0", lifespan=ciclo_de_vida)
app.include_router(api.router)
app.add_middleware(Protecao)
silenciar_health()


@app.get("/health")
def health():
    return {"status": "ok", "servico": "loja"}


@app.get("/", response_class=HTMLResponse)
def catalogo(request: Request, session: SessionDep):
    produtos = session.scalars(
        select(LojaProduto).order_by((LojaProduto.estoque > 0).desc(), LojaProduto.nome)
    ).all()
    return templates.TemplateResponse(request, "catalogo.html", {"produtos": produtos, "erro": ""})


@app.post("/checkout")
async def checkout(request: Request, session: SessionDep):
    form = await request.form()
    # O resto bloqueia (banco e chamada ao hub): fora do laço de eventos. No deploy de serviço
    # único, o hub está no mesmo processo; bloquear o laço aqui travava a loja esperando um hub
    # que não conseguia responder (ADR 0008).
    return await run_in_threadpool(_fechar_compra, request, form, session)


def _fechar_compra(request: Request, form, session: Session):
    quantidades = {}
    for chave, valor in form.items():
        if chave.startswith("qtd_"):
            try:
                quantidades[chave[4:]] = int(valor or 0)
            except ValueError:
                quantidades[chave[4:]] = 0
    try:
        pedido = servico.fechar_pedido(
            session,
            quantidades,
            nome=str(form.get("nome", "")),
            email=str(form.get("email", "")),
            documento=str(form.get("documento", "")),
        )
    except servico.CheckoutInvalido as exc:
        session.rollback()
        produtos = session.scalars(
            select(LojaProduto).order_by((LojaProduto.estoque > 0).desc(), LojaProduto.nome)
        ).all()
        return templates.TemplateResponse(
            request,
            "catalogo.html",
            {"produtos": produtos, "erro": str(exc), "form": form},
            status_code=422,
        )
    servico.enviar_ao_hub(session, pedido)
    return RedirectResponse(f"{_base(request)}/pedidos/{pedido.codigo}", status_code=303)


def _pedido_pelo_codigo(session: Session, codigo: str) -> LojaPedido | None:
    return session.scalars(select(LojaPedido).where(LojaPedido.codigo == codigo)).first()


@app.get("/pedidos/{codigo}", response_class=HTMLResponse)
def ver_pedido(request: Request, codigo: str, session: SessionDep):
    pedido = _pedido_pelo_codigo(session, codigo)
    if pedido is None:
        raise HTTPException(404, "Pedido não encontrado")
    return templates.TemplateResponse(
        request, "pedido.html", {"pedido": pedido, "hub": get_settings().hub_webhook_url}
    )


@app.post("/pedidos/{codigo}/cancelar")
def cancelar_pedido(request: Request, codigo: str, session: SessionDep):
    pedido = _pedido_pelo_codigo(session, codigo)
    if pedido is None:
        raise HTTPException(404, "Pedido não encontrado")
    servico.cancelar(session, pedido)
    return RedirectResponse(f"{_base(request)}/pedidos/{pedido.codigo}", status_code=303)


@app.post("/pedidos/{codigo}/reenviar")
def reenviar(request: Request, codigo: str, session: SessionDep):
    pedido = _pedido_pelo_codigo(session, codigo)
    if pedido is None:
        raise HTTPException(404, "Pedido não encontrado")
    if pedido.envio_hub != "enviado" and pedido.cancelado_em is None:
        servico.enviar_ao_hub(session, pedido)
    return RedirectResponse(f"{_base(request)}/pedidos/{pedido.codigo}", status_code=303)
