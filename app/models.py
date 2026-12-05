from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class ErpToken(Base):
    """Tokens OAuth2 de um ERP. Os valores ficam criptografados (Fernet)."""

    __tablename__ = "erp_tokens"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    access_token_enc: Mapped[str] = mapped_column(Text)
    refresh_token_enc: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OAuthState(Base):
    """Valor 'state' do OAuth2: protege o callback contra CSRF. Vale uma vez só."""

    __tablename__ = "oauth_states"

    state: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Pedido(Base):
    """Pedido recebido de um canal de venda (a loja) e o seu estado no ERP."""

    __tablename__ = "pedidos"
    __table_args__ = (UniqueConstraint("origem", "id_externo", name="uq_pedido_origem_externo"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    origem: Mapped[str] = mapped_column(String(30))
    id_externo: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="recebido")
    cliente_nome: Mapped[str] = mapped_column(String(120))
    cliente_email: Mapped[str] = mapped_column(String(160), default="")
    cliente_documento: Mapped[str] = mapped_column(String(14), default="")
    itens: Mapped[list] = mapped_column(JSONB)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    erp_pedido_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    ultimo_erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    eventos: Mapped[list["PedidoEvento"]] = relationship(
        back_populates="pedido", order_by="PedidoEvento.id", cascade="all, delete-orphan"
    )


class PedidoEvento(Base):
    """Linha do tempo do pedido: cada passo fica registrado (vai para o painel na etapa 8)."""

    __tablename__ = "pedido_eventos"

    id: Mapped[int] = mapped_column(primary_key=True)
    pedido_id: Mapped[int] = mapped_column(ForeignKey("pedidos.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(30))
    detalhe: Mapped[str] = mapped_column(Text, default="")
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    pedido: Mapped[Pedido] = relationship(back_populates="eventos")


class ProdutoErp(Base):
    """Cache SKU -> id do produto no ERP. Evita varrer o catálogo a cada pedido."""

    __tablename__ = "produtos_erp"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    codigo: Mapped[str] = mapped_column(String(60), primary_key=True)
    erp_id: Mapped[int] = mapped_column(BigInteger)
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ClienteErp(Base):
    """Cache cliente -> contato no ERP (chave: CPF ou, sem CPF, e-mail)."""

    __tablename__ = "clientes_erp"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    chave: Mapped[str] = mapped_column(String(160), primary_key=True)
    erp_contato_id: Mapped[int] = mapped_column(BigInteger)


class Tarefa(Base):
    """Uma unidade de trabalho da fila (ex.: enviar o pedido 12 ao ERP).

    Ciclo: pendente -> executando (com lease) -> concluida | pendente (nova tentativa) | morta.
    Só pode existir UMA tarefa ativa (pendente/executando) por tipo e pedido: índice único parcial.
    """

    __tablename__ = "tarefas"
    __table_args__ = (
        Index("ix_tarefas_fila", "status", "proxima_execucao"),
        Index(
            "uq_tarefa_ativa_por_pedido",
            "tipo",
            "pedido_id",
            unique=True,
            postgresql_where=text("status IN ('pendente', 'executando')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(40))
    pedido_id: Mapped[int | None] = mapped_column(
        ForeignKey("pedidos.id", ondelete="CASCADE"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="pendente", server_default="pendente")
    tentativas: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Só aumenta (a cada reivindicação). É o token de fencing: "tentativas" pode voltar
    # (pausa por login, reprocessamento) e por isso não serve para isso.
    execucao: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    proxima_execucao: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ultimo_erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
