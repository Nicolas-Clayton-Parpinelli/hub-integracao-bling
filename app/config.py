from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida de variáveis de ambiente (ou do arquivo .env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://hub:hub@localhost:5432/hub"
    # "mock" usa o Bling falso; "real" usa a API v3 de verdade.
    erp_backend: str = "mock"

    # Credenciais do aplicativo cadastrado no Bling (Central de Extensões > Área do integrador).
    bling_client_id: str = ""
    bling_client_secret: str = ""
    bling_redirect_uri: str = "http://localhost:8000/bling/callback"

    # Endereços oficiais da API v3. Só mudam nos testes.
    bling_oauth_url: str = "https://www.bling.com.br/Api/v3/oauth"
    bling_api_url: str = "https://api.bling.com.br/Api/v3"

    # Chave Fernet que criptografa os tokens no banco. Gere com:
    # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    token_encryption_key: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
