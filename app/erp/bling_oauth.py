"""Fluxo OAuth2 (Authorization Code) da API v3 do Bling.

Regras do Bling que este módulo respeita:
- client_id e client_secret vão por HTTP Basic, nunca no corpo;
- o code precisa ser trocado em até 30 segundos;
- o refresh token vale 30 dias;
- mais de 20 chamadas a /oauth/token em 60 s bloqueiam o IP por 60 minutos,
  por isso o refresh é feito com a linha do token travada (um processo por vez).
"""

import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx2
from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.config import get_settings
from app.erp import token_store
from app.erp.base import ErpAuthError, ErpUnavailable
from app.metricas import Cronometro
from app.models import OAuthState

STATE_VALIDADE = timedelta(minutes=10)
HEADERS_JWT = {"enable-jwt": "1"}


def provider() -> str:
    """Chave dos tokens no banco: 'bling' ou 'bling-falso'. Trocar de ERP não mistura tokens."""
    return get_settings().erp().provider


def verificar_configuracao() -> None:
    """Falha antes de mandar a pessoa ao Bling, e não depois de ela autorizar."""
    erp = get_settings().erp()
    if not erp.client_id or not erp.client_secret:
        raise ErpAuthError("Credenciais do aplicativo não configuradas (veja o .env.example)")
    token_store.validar_chave()


def url_de_autorizacao(session: Session) -> str:
    verificar_configuracao()
    state = secrets.token_urlsafe(32)
    session.add(OAuthState(state=state))
    session.flush()
    params = {
        "response_type": "code",
        "client_id": get_settings().erp().client_id,
        "state": state,
    }
    return f"{get_settings().erp().authorize_url}?{urlencode(params)}"


def consumir_state(session: Session, state: str) -> bool:
    """Valida e apaga o state (uso único). Também limpa os vencidos."""
    limite = datetime.now(UTC) - STATE_VALIDADE
    session.execute(delete(OAuthState).where(OAuthState.created_at < limite))
    apagados = session.execute(delete(OAuthState).where(OAuthState.state == state)).rowcount
    return apagados == 1


def _pedir_token(dados: dict, transport: httpx2.BaseTransport | None = None) -> token_store.Tokens:
    s = get_settings().erp()
    if not s.client_id or not s.client_secret:
        raise ErpAuthError("BLING_CLIENT_ID/BLING_CLIENT_SECRET não configurados")
    with Cronometro(s.provider, "POST /oauth/token") as c:
        try:
            with httpx2.Client(transport=transport, timeout=15) as client:
                resp = client.post(
                    s.token_url,
                    data=dados,
                    auth=httpx2.BasicAuth(s.client_id, s.client_secret),
                    headers={**HEADERS_JWT, "Accept": "1.0"},
                )
        except httpx2.TransportError as exc:
            raise ErpUnavailable("Falha de rede ao pedir token ao Bling") from exc
        c.status = resp.status_code

    if resp.status_code >= 500:
        raise ErpUnavailable(f"Bling indisponível ao pedir token (HTTP {resp.status_code})")
    if resp.status_code != 200:
        # 400/401: code vencido, refresh revogado ou credenciais erradas.
        raise ErpAuthError(f"Bling recusou o token (HTTP {resp.status_code}): {resp.text[:200]}")

    body = resp.json()
    return token_store.Tokens(
        access_token=body["access_token"],
        refresh_token=body["refresh_token"],
        expires_at=token_store.calcular_expiracao(body["expires_in"]),
    )


def trocar_code(session: Session, code: str, transport=None) -> token_store.Tokens:
    tokens = _pedir_token({"grant_type": "authorization_code", "code": code}, transport)
    token_store.salvar(session, provider(), tokens)
    return tokens


def token_valido(session: Session, transport=None, *, forcar_refresh: bool = False) -> str:
    """Devolve um access token válido, renovando se estiver perto de vencer.

    A renovação acontece com a linha travada. Se outro processo já renovou
    enquanto este esperava a trava, o token novo é usado e nada é pedido ao Bling.
    """
    atual = token_store.carregar(session, provider())
    if atual is None:
        raise ErpAuthError("Bling não conectado: acesse /bling/login")
    if not forcar_refresh and not atual.expira_em_breve():
        return atual.access_token

    travado = token_store.carregar(session, provider(), para_atualizar=True)
    if travado.access_token != atual.access_token and not travado.expira_em_breve():
        session.commit()
        return travado.access_token

    novos = _pedir_token(
        {"grant_type": "refresh_token", "refresh_token": travado.refresh_token}, transport
    )
    token_store.salvar(session, provider(), novos)
    session.commit()
    return novos.access_token
