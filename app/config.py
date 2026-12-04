from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuração lida de variáveis de ambiente (ou do arquivo .env)."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://hub:hub@localhost:5432/hub"
    # "mock" usa o Bling falso; "real" usa a API v3 de verdade (só se o passo 0 der certo).
    erp_backend: str = "mock"


@lru_cache
def get_settings() -> Settings:
    return Settings()
