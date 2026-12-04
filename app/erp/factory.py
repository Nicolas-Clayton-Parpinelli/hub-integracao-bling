from sqlalchemy.orm import Session

from app.erp import bling_oauth
from app.erp.base import ErpClient
from app.erp.bling_client import BlingClient


def criar_erp_client(session: Session) -> ErpClient:
    """Mesmo adaptador para o Bling real e o falso: os endereços vêm de Settings.erp()."""
    return BlingClient(lambda forcar: bling_oauth.token_valido(session, forcar_refresh=forcar))
