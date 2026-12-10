from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet

from app.config import get_settings
from app.erp import token_store
from app.erp.base import ErpAuthError
from app.models import ErpToken


def _tokens(minutos=60):
    return token_store.Tokens(
        access_token="acesso-123",
        refresh_token="refresh-456",
        expires_at=datetime.now(UTC) + timedelta(minutes=minutos),
    )


def test_tokens_ficam_criptografados_no_banco(session):
    token_store.salvar(session, "bling", _tokens())
    linha = session.get(ErpToken, "bling")
    assert "acesso-123" not in linha.access_token_enc
    assert "refresh-456" not in linha.refresh_token_enc
    assert token_store.carregar(session, "bling").access_token == "acesso-123"


def test_chave_errada_gera_erro_de_autenticacao(session, monkeypatch):
    token_store.salvar(session, "bling", _tokens())
    monkeypatch.setattr(get_settings(), "token_encryption_key", Fernet.generate_key().decode())
    with pytest.raises(ErpAuthError, match="chave"):
        token_store.carregar(session, "bling")


def test_expira_em_breve_usa_margem_de_5_minutos():
    assert _tokens(minutos=3).expira_em_breve()
    assert not _tokens(minutos=30).expira_em_breve()


def test_segredo_longo_que_nao_e_fernet_vira_chave(monkeypatch):
    from app.config import get_settings
    from app.erp import token_store

    monkeypatch.setattr(get_settings(), "token_encryption_key", "x+/" * 20)  # como o do Render
    f = token_store._fernet()
    assert f.decrypt(f.encrypt(b"oi")) == b"oi"
