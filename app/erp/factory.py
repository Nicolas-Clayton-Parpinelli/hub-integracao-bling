from sqlalchemy.orm import Session

from app.config import get_settings
from app.erp import bling_oauth
from app.erp.base import ErpClient
from app.erp.bling_client import BlingClient


def criar_erp_client(session: Session) -> ErpClient:
    backend = get_settings().erp_backend
    if backend == "real":
        return BlingClient(lambda forcar: bling_oauth.token_valido(session, forcar_refresh=forcar))
    if backend == "mock":
        raise NotImplementedError("O Bling falso entra no próximo PR (etapa 2B)")
    raise ValueError(f"ERP_BACKEND inválido: {backend!r} (use 'mock' ou 'real')")
