"""Rotas para conectar a conta do Bling (OAuth2)."""

import hmac
from typing import Annotated
from urllib.parse import parse_qs, urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session
from app.erp import bling_oauth, token_store
from app.erp.base import ErpError
from app.models import Pedido
from app.painel import sessao
from app.routes.fila import Admin

router = APIRouter(prefix="/bling", tags=["bling"])
SessionDep = Annotated[Session, Depends(get_session)]


COOKIE_STATE = "bling_oauth_state"


@router.get("/login")
def login(request: Request, session: SessionDep):
    """Só quem está logado no painel conecta a conta: sem isso, qualquer pessoa trocava o
    login do hub pelo dela (juiz de segurança, etapa 10)."""
    if sessao.sessao_valida(request.cookies.get(sessao.COOKIE)) != "admin":
        return RedirectResponse("/painel/entrar?motivo=bling", status_code=303)
    try:
        url = bling_oauth.url_de_autorizacao(session)
    except ErpError as exc:
        raise HTTPException(500, f"Configuração incompleta: {exc}") from exc
    session.commit()
    resposta = RedirectResponse(url, status_code=302)
    # O state também fica neste navegador: o callback só aceita o state de quem começou.
    # Lax (e não Strict): o callback é uma navegação vinda do site do Bling.
    resposta.set_cookie(
        COOKIE_STATE,
        parse_qs(urlparse(url).query)["state"][0],
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=get_settings().painel_cookie_seguro,
        path="/bling",
    )
    return resposta


@router.get("/callback", response_class=HTMLResponse)
def callback(
    request: Request,
    session: SessionDep,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
):
    if error:
        raise HTTPException(400, f"Bling negou a autorização: {error}")
    if not code or not state:
        raise HTTPException(400, "Faltam os parâmetros code e state")
    do_navegador = request.cookies.get(COOKIE_STATE, "")
    if not hmac.compare_digest(do_navegador.encode(), state.encode()):
        raise HTTPException(400, "Este navegador não começou a conexão. Comece de novo pelo painel")
    if not bling_oauth.consumir_state(session, state):
        session.commit()
        raise HTTPException(400, "State inválido ou vencido. Comece de novo em /bling/login")
    try:
        tokens = bling_oauth.trocar_code(session, code)
    except ErpError as exc:
        session.commit()
        raise HTTPException(502, str(exc)) from exc
    session.commit()
    resposta = HTMLResponse(
        "<h1>Bling conectado</h1>"
        f"<p>O token vale até {tokens.expires_at:%d/%m/%Y %H:%M} (UTC) e é renovado sozinho.</p>"
        '<p><a href="/painel">Voltar ao painel</a></p>'
    )
    resposta.delete_cookie(COOKIE_STATE, path="/bling")
    return resposta


@router.get("/status")
def status(session: SessionDep, _: Admin):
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
