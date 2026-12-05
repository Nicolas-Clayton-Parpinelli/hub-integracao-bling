import os

from cryptography.fernet import Fernet

# Precisa vir antes de qualquer import do app: as configurações ficam em cache.
# Valores fixos de propósito: os testes nunca usam as chaves reais de um .env local.
os.environ["TOKEN_ENCRYPTION_KEY"] = Fernet.generate_key().decode()
os.environ["BLING_CLIENT_ID"] = "cliente-teste"
os.environ["BLING_CLIENT_SECRET"] = "segredo-teste"
os.environ["BLING_OAUTH_URL"] = "https://www.bling.com.br/Api/v3/oauth"
os.environ["BLING_API_URL"] = "https://api.bling.com.br/Api/v3"
os.environ["ERP_BACKEND"] = "real"  # os testes do modo mock trocam isto pontualmente
os.environ["LOJA_WEBHOOK_SECRET"] = "segredo-webhook-teste"

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import get_engine  # noqa: E402


@pytest.fixture
def session():
    with Session(get_engine()) as s:
        s.execute(
            text(
                "TRUNCATE erp_tokens, oauth_states, webhook_eventos, tarefas, pedidos,"
                " pedido_eventos, produtos_erp, clientes_erp, loja_produtos, loja_pedidos,"
                " loja_pedido_itens RESTART IDENTITY"
            )
        )
        s.commit()
        yield s
        s.rollback()
