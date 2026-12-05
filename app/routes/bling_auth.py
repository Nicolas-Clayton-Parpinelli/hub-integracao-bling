"""Rotas para conectar a conta do Bling (OAuth2)."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_session
from app.erp import bling_oauth, token_store
from app.erp.base import ErpError
from app.models import Pedido

router = APIRouter(prefix="/bling", tags=["bling"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("/login")
def login(session: SessionDep):
    try:
        url = bling_oauth.url_de_autorizacao(session)
    except ErpError as exc:
        raise HTTPException(500, f"Configuração incompleta: {exc}") from exc
    session.commit()
    return RedirectResponse(url, status_code=302)


@router.get("/callback", response_class=HTMLResponse)
def callback(
    session: SessionDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    if error:
        raise HTTPException(400, f"Bling negou a autorização: {error}")
    if not code or not state:
        raise HTTPException(400, "Faltam os parâmetros code e state")
    if not bling_oauth.consumir_state(session, state):
        session.commit()
        raise HTTPException(400, "State inválido ou vencido. Comece de novo em /bling/login")
    try:
        tokens = bling_oauth.trocar_code(session, code)
    except ErpError as exc:
        session.commit()
        raise HTTPException(502, str(exc)) from exc
    session.commit()
    return (
        "<h1>Bling conectado</h1>"
        f"<p>O token vale até {tokens.expires_at:%d/%m/%Y %H:%M} (UTC) e é renovado sozinho.</p>"
        '<p><a href="/bling/status">Ver status</a></p>'
    )


@router.get("/status")
def status(session: SessionDep):
    """Mostra se há conexão. Nunca devolve o token."""
    try:
        tokens = token_store.carregar(session, bling_oauth.provider())
    except ErpError as exc:
        return {"conectado": False, "erro": str(exc)}
    parados = session.scalar(
        select(func.count()).select_from(Pedido).where(Pedido.status == "aguardando_login")
    )
    if tokens is None:
        return {"conectado": False, "pedidos_aguardando_login": parados}
    return {
        "conectado": True,
        "token_expira_em": tokens.expires_at.isoformat(),
        "pedidos_aguardando_login": parados,
    }
