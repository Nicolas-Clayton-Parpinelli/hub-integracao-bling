"""Guarda os tokens OAuth2 no PostgreSQL, criptografados.

Se o banco vazar, os tokens não servem sem a TOKEN_ENCRYPTION_KEY,
que fica só na variável de ambiente.
"""

import base64
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.erp.base import ErpAuthError
from app.models import ErpToken


@dataclass
class Tokens:
    access_token: str
    refresh_token: str
    expires_at: datetime

    def expira_em_breve(self, margem: timedelta = timedelta(minutes=5)) -> bool:
        return datetime.now(UTC) + margem >= self.expires_at


def _fernet() -> Fernet:
    key = get_settings().token_encryption_key
    if not key:
        raise ErpAuthError("TOKEN_ENCRYPTION_KEY não configurada (veja o .env.example)")
    try:
        return Fernet(key.encode())
    except ValueError as exc:
        if len(key) < 32:
            raise ErpAuthError(
                "TOKEN_ENCRYPTION_KEY inválida: gere com o comando do .env.example"
            ) from exc
    # Um segredo longo que não é chave Fernet (como o "Generate" do Render) vira uma chave por
    # SHA-256. Assim o segredo nasce no painel do Render e não passa por ninguém.
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))


def validar_chave() -> None:
    _fernet()


def salvar(session: Session, provider: str, tokens: Tokens) -> None:
    f = _fernet()
    row = session.get(ErpToken, provider)
    if row is None:
        row = ErpToken(provider=provider)
        session.add(row)
    row.access_token_enc = f.encrypt(tokens.access_token.encode()).decode()
    row.refresh_token_enc = f.encrypt(tokens.refresh_token.encode()).decode()
    row.expires_at = tokens.expires_at
    session.flush()


def carregar(session: Session, provider: str, *, para_atualizar: bool = False) -> Tokens | None:
    """Lê os tokens. Com para_atualizar=True, trava a linha (SELECT ... FOR UPDATE)
    para que dois processos não renovem o mesmo refresh token ao mesmo tempo."""
    stmt = select(ErpToken).where(ErpToken.provider == provider)
    if para_atualizar:
        stmt = stmt.with_for_update()
    row = session.scalars(stmt).first()
    if row is None:
        return None
    f = _fernet()
    try:
        return Tokens(
            access_token=f.decrypt(row.access_token_enc.encode()).decode(),
            refresh_token=f.decrypt(row.refresh_token_enc.encode()).decode(),
            expires_at=row.expires_at,
        )
    except InvalidToken as exc:
        raise ErpAuthError("Tokens não puderam ser lidos: a chave de criptografia mudou?") from exc


def calcular_expiracao(expires_in: int) -> datetime:
    return datetime.now(UTC) + timedelta(seconds=int(expires_in))
