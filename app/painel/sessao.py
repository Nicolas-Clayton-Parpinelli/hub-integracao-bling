"""Login do painel: o ADMIN_TOKEN abre uma sessão de 12 h num cookie assinado.

Só a biblioteca padrão (hmac, secrets): sem dependência nova. A chave do cookie deriva do
ADMIN_TOKEN, então trocar o token derruba todas as sessões. Cada formulário leva um token CSRF
derivado do cookie; o cookie é HttpOnly e SameSite=Strict, e Secure quando o painel está no ar.
"""

import hashlib
import hmac
import secrets
import time

from fastapi import HTTPException, Request

from app.config import get_settings

COOKIE = "painel_sessao"
DURACAO_S = 12 * 3600


class PrecisaEntrar(Exception):
    """Sem sessão válida: a rota manda para /painel/entrar."""


def _chave() -> bytes:
    token = get_settings().admin_token
    if not token:
        raise HTTPException(503, "ADMIN_TOKEN não configurado: o painel fica fechado")
    return hashlib.sha256(b"painel-sessao:" + token.encode()).digest()


def _assinar(texto: str) -> str:
    return hmac.new(_chave(), texto.encode(), hashlib.sha256).hexdigest()


def token_confere(informado: str) -> bool:
    esperado = get_settings().admin_token
    return bool(esperado) and hmac.compare_digest(informado.encode(), esperado.encode())


def nova_sessao(agora: float | None = None) -> str:
    expira = int((agora or time.time()) + DURACAO_S)
    corpo = f"{expira}.{secrets.token_hex(16)}"
    return f"{corpo}.{_assinar(corpo)}"


def sessao_valida(valor: str | None, agora: float | None = None) -> bool:
    if not valor or valor.count(".") != 2:
        return False
    expira, nonce, assinatura = valor.split(".")
    if not hmac.compare_digest(assinatura.encode(), _assinar(f"{expira}.{nonce}").encode()):
        return False
    return expira.isdigit() and int(expira) > (agora or time.time())


def csrf_de(sessao: str) -> str:
    return _assinar("csrf:" + sessao)[:32]


def exigir_sessao(request: Request) -> str:
    valor = request.cookies.get(COOKIE)
    if not sessao_valida(valor):
        raise PrecisaEntrar()
    return valor


async def exigir_csrf(request: Request) -> str:
    """Para POST: sessão válida e o token CSRF do formulário batendo com ela."""
    sessao = exigir_sessao(request)
    form = await request.form()
    if not hmac.compare_digest(str(form.get("csrf", "")).encode(), csrf_de(sessao).encode()):
        raise HTTPException(403, "Formulário expirado: recarregue a página")
    return sessao


def gravar_cookie(resposta, valor: str) -> None:
    resposta.set_cookie(
        COOKIE,
        valor,
        max_age=DURACAO_S,
        httponly=True,
        samesite="strict",
        secure=get_settings().painel_cookie_seguro,
        # "/" e não "/painel": o início da conexão com o Bling (/bling/login) também exige a sessão.
        path="/",
    )
