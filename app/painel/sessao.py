"""Login do painel: o ADMIN_TOKEN abre uma sessão de 12 h num cookie assinado.

Só a biblioteca padrão (hmac, secrets): sem dependência nova. A chave do cookie deriva do
ADMIN_TOKEN, então trocar o token derruba todas as sessões. Cada formulário leva um token CSRF
derivado do cookie; o cookie é HttpOnly e SameSite=Strict, e Secure quando o painel está no ar.
"""

import hashlib
import hmac
import secrets
import time
from dataclasses import dataclass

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


@dataclass(frozen=True)
class Sessao:
    valor: str
    papel: str  # "admin" ou "visitante"

    @property
    def admin(self) -> bool:
        return self.papel == "admin"

    def pode_agir(self) -> bool:
        """Visitante só mexe na demonstração com o Bling falso, que recomeça do zero a cada
        subida. Com o Bling real, o visitante só olha."""
        s = get_settings()
        demo = s.erp_backend == "mock" and s.demo_recomecar_ao_subir
        return self.admin or demo


PAPEIS = {"admin": DURACAO_S, "visitante": 2 * 3600}


def nova_sessao(agora: float | None = None, papel: str = "admin") -> str:
    expira = int((agora or time.time()) + PAPEIS[papel])
    corpo = f"{expira}.{secrets.token_hex(16)}.{papel}"
    return f"{corpo}.{_assinar(corpo)}"


def sessao_valida(valor: str | None, agora: float | None = None) -> str | None:
    """Devolve o papel da sessão, ou None. O papel faz parte do que é assinado: ninguém se
    promove de visitante a admin editando o cookie."""
    if not valor or valor.count(".") != 3:
        return None
    expira, nonce, papel, assinatura = valor.split(".")
    if not hmac.compare_digest(assinatura.encode(), _assinar(f"{expira}.{nonce}.{papel}").encode()):
        return None
    if papel not in PAPEIS or not expira.isdigit() or int(expira) <= (agora or time.time()):
        return None
    return papel


def csrf_de(sessao: str) -> str:
    return _assinar("csrf:" + sessao)[:32]


def exigir_sessao(request: Request) -> Sessao:
    valor = request.cookies.get(COOKIE)
    papel = sessao_valida(valor)
    if papel is None:
        raise PrecisaEntrar()
    return Sessao(valor, papel)


async def exigir_csrf(request: Request) -> Sessao:
    """Para POST: sessão válida e o token CSRF do formulário batendo com ela."""
    sessao = exigir_sessao(request)
    form = await request.form()
    if not hmac.compare_digest(str(form.get("csrf", "")).encode(), csrf_de(sessao.valor).encode()):
        raise HTTPException(403, "Formulário expirado: recarregue a página")
    return sessao


def exigir_quem_pode_agir(sessao: Sessao) -> None:
    if not sessao.pode_agir():
        raise HTTPException(403, "Visitante só olha: esta ação é do administrador")


def gravar_cookie(resposta, valor: str) -> None:
    resposta.set_cookie(
        COOKIE,
        valor,
        max_age=PAPEIS.get(valor.split(".")[2], DURACAO_S) if valor.count(".") == 3 else DURACAO_S,
        httponly=True,
        samesite="strict",
        secure=get_settings().painel_cookie_seguro,
        # "/" e não "/painel": o início da conexão com o Bling (/bling/login) também exige a sessão.
        path="/",
    )
