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
os.environ["ADMIN_TOKEN"] = "admin-teste"

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import get_engine  # noqa: E402


@pytest.fixture
def session():
    with Session(get_engine()) as s:
        s.execute(
            text(
                "TRUNCATE erp_tokens, oauth_states, webhook_eventos, estoque_sincronizado,"
                " tarefas, pedidos, pedido_eventos, produtos_erp, clientes_erp,"
                " loja_produtos, loja_pedidos, loja_pedido_itens, reconciliacao_execucoes,"
                " divergencias, metricas_minuto RESTART IDENTITY"
            )
        )
        s.commit()
        yield s
        s.rollback()


@pytest.fixture(autouse=True)
def loja_falsa(monkeypatch):
    """Nos testes, o hub fala com uma loja em memória (a API real da loja tem testes próprios)."""
    from app.fila import worker
    from app.routes import estoque as rota_estoque
    from tests.ajuda_fila import LojaFalsa

    falsa = LojaFalsa()
    monkeypatch.setattr(worker, "criar_loja_client", lambda: falsa)
    monkeypatch.setattr(rota_estoque, "criar_loja_client", lambda: falsa)
    return falsa


@pytest.fixture(autouse=True)
def limitador_zerado():
    """O limite de requisições por IP é global no processo; os testes não devem se somar."""
    from app import protecao

    protecao.LIMITADOR = protecao.Limitador()
    yield
