from dataclasses import dataclass
from functools import lru_cache

from pydantic import field_validator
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

    # Bling falso. A URL pública é a que o navegador abre (tela de autorizar);
    # a interna é a que o hub usa dentro do Docker (nome do serviço no compose).
    mock_bling_url_publica: str = "http://localhost:8001"
    mock_bling_url_interna: str = "http://localhost:8001"
    mock_bling_client_id: str = "hub-local"
    mock_bling_client_secret: str = "segredo-local"

    # Segredo compartilhado com a loja para assinar os webhooks (HMAC-SHA256).
    loja_webhook_secret: str = ""
    # Para onde a loja manda os pedidos (no compose: http://api:8000/...).
    hub_webhook_url: str = "http://localhost:8000/webhooks/loja/pedidos"

    # Onde o hub fala com a loja (no compose: http://loja:8002).
    loja_api_url: str = "http://localhost:8002"

    # Estoque (ADR 0005). Situações do pedido no ERP que NÃO reservam mais estoque.
    # Padrão 9 (Atendido) e 12 (Cancelado), SUPONDO que a conta lança o estoque ao passar
    # para Atendido (Gerenciador de transições). Se a sua conta lança em outra situação,
    # troque aqui; senão a loja pode vender de mais. O gravador lista as situações da conta.
    estoque_situacoes_sem_reserva: str = "9,12"
    # True se o ERP já desconta pedidos em aberto do saldo (aí o hub não desconta de novo).
    # Na conta de teste do Bling, um pedido em aberto não mexeu no saldo: por isso False.
    erp_reserva_pedidos_em_aberto: bool = False
    # Situação "Cancelado" do pedido de venda no ERP. 12 no Bling falso; confira na sua conta
    # do Bling com o gravador (scripts/gravar_respostas.py lista as situações) antes de usar.
    erp_situacao_cancelado: int = 12

    # Tempo máximo de cada chamada ao ERP. Passou disso, a fila trata como falha temporária.
    erp_timeout_s: float = 20.0

    # Fila de tarefas. Espera entre tentativas: base * 2^(n-1), com teto e variação aleatória.
    fila_base_s: float = 2.0
    fila_teto_s: float = 300.0
    fila_max_tentativas: int = 8
    fila_piso_429_s: float = 15.0  # depois de um 429, nunca tentar antes disso
    fila_espera_login_s: float = 300.0  # sem token válido: pausa sem gastar tentativa
    fila_lease_s: int = 120  # tempo que um worker "segura" a tarefa antes do reaper devolver
    fila_intervalo_s: float = 1.0  # o worker procura trabalho a cada X segundos quando ociosa

    # Hora (no fuso do Brasil) a partir da qual roda a reconciliação do dia; -1 desliga.
    reconciliacao_hora: int = 3
    # Cookie do painel só por HTTPS. Desligado no localhost; ligado no deploy.
    painel_cookie_seguro: bool = False
    # Botão "Entrar como visitante" no painel: vê tudo com os nomes mascarados. Só age (caos,
    # aprovar, reprocessar) na demonstração com o Bling falso. Desligado por padrão.
    painel_visitante: bool = False
    # Token das rotas administrativas e do login do painel.
    admin_token: str = ""
    # Protege os botões do Bling falso (/_caos, /_reset, /_estoque_sem_aviso) quando publicado.
    # Vazio no compose: lá eles ficam abertos para os testes.
    mock_bling_admin_token: str = ""

    # Deploy de demonstração com o Bling falso: zera os dados e reconecta a cada subida
    # (o simulador vive na memória). Nunca liga sozinho; nunca vale com o Bling real.
    demo_recomecar_ao_subir: bool = False

    # Atrás de um proxy (Render), o IP real vem no X-Forwarded-For. Sem proxy, deixe false:
    # senão qualquer um forja o cabeçalho e escapa do limite de requisições.
    confiar_x_forwarded_for: bool = False

    # "producao" liga as conferências de segurança na subida (ver problemas_de_producao).
    ambiente: str = "local"
    # Conexões por processo. No deploy de serviço único, API e worker dividem o mesmo pool,
    # e o pooler do Supabase grátis tem poucas conexões.
    db_pool_size: int = 5
    db_max_overflow: int = 2

    # Chave Fernet que criptografa os tokens no banco. Gere com:
    # python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    token_encryption_key: str = ""

    @field_validator("database_url")
    @classmethod
    def _driver_psycopg(cls, valor: str) -> str:
        """O Supabase e o Render entregam 'postgresql://...'; o SQLAlchemy precisa do driver."""
        for prefixo in ("postgresql://", "postgres://"):
            if valor.startswith(prefixo):
                return "postgresql+psycopg://" + valor[len(prefixo) :]
        return valor

    def problemas_de_producao(self) -> list[str]:
        """O que impede subir na internet. Vazio = pode subir."""
        problemas = []
        if len(self.admin_token) < 32:
            problemas.append("ADMIN_TOKEN precisa ter pelo menos 32 caracteres")
        if not self.token_encryption_key:
            problemas.append("TOKEN_ENCRYPTION_KEY não configurada")
        if len(self.loja_webhook_secret) < 32:
            problemas.append("LOJA_WEBHOOK_SECRET precisa ter pelo menos 32 caracteres")
        if not self.painel_cookie_seguro:
            problemas.append("PAINEL_COOKIE_SEGURO precisa ser true (cookie só por HTTPS)")
        if "localhost" in self.database_url or "@db:" in self.database_url:
            problemas.append("DATABASE_URL aponta para um banco local")
        if self.erp_backend == "mock":
            if self.mock_bling_client_secret == "segredo-local":
                problemas.append("MOCK_BLING_CLIENT_SECRET está com o valor padrão do repositório")
            if len(self.mock_bling_admin_token) < 32:
                problemas.append("MOCK_BLING_ADMIN_TOKEN precisa ter pelo menos 32 caracteres")
        return problemas

    def situacoes_sem_reserva(self) -> set[int]:
        return {int(x) for x in self.estoque_situacoes_sem_reserva.split(",") if x.strip()}

    def erp(self) -> "ErpEndpoints":
        """Endereços e credenciais do ERP ativo. O hub usa o mesmo código para os dois:
        só os endereços mudam."""
        if self.erp_backend == "mock":
            return ErpEndpoints(
                provider="bling-falso",
                authorize_url=f"{self.mock_bling_url_publica}/Api/v3/oauth/authorize",
                token_url=f"{self.mock_bling_url_interna}/Api/v3/oauth/token",
                api_url=f"{self.mock_bling_url_interna}/Api/v3",
                client_id=self.mock_bling_client_id,
                client_secret=self.mock_bling_client_secret,
            )
        if self.erp_backend == "real":
            return ErpEndpoints(
                provider="bling",
                authorize_url=f"{self.bling_oauth_url}/authorize",
                token_url=f"{self.bling_oauth_url}/token",
                api_url=self.bling_api_url,
                client_id=self.bling_client_id,
                client_secret=self.bling_client_secret,
            )
        raise ValueError(f"ERP_BACKEND inválido: {self.erp_backend!r} (use 'mock' ou 'real')")


@dataclass(frozen=True)
class ErpEndpoints:
    provider: str
    authorize_url: str
    token_url: str
    api_url: str
    client_id: str
    client_secret: str


@lru_cache
def get_settings() -> Settings:
    return Settings()


def conferir_producao() -> None:
    """Em produção (AMBIENTE=producao), não sobe com segredo fraco, cookie sem HTTPS ou banco
    local. Roda na subida de todo ponto de entrada: hub, worker e serviço único."""
    s = get_settings()
    if s.ambiente != "producao":
        return
    problemas = s.problemas_de_producao()
    if problemas:
        raise RuntimeError("Configuração insegura para a internet: " + "; ".join(problemas))
