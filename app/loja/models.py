import secrets
from datetime import datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class LojaProduto(Base):
    __tablename__ = "loja_produtos"

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(String(60), unique=True)
    nome: Mapped[str] = mapped_column(String(200))
    preco: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    estoque: Mapped[int] = mapped_column(Integer, default=0)
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class LojaPedido(Base):
    __tablename__ = "loja_pedidos"

    id: Mapped[int] = mapped_column(primary_key=True)
    cliente_nome: Mapped[str] = mapped_column(String(120))
    cliente_email: Mapped[str] = mapped_column(String(160), default="")
    cliente_documento: Mapped[str] = mapped_column(String(14), default="")
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    # pendente -> enviado (o hub confirmou) | falha_envio (o hub não respondeu)
    envio_hub: Mapped[str] = mapped_column(String(20), default="pendente")
    hub_pedido_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Endereço público do pedido. O id é sequencial: na URL, qualquer um via o pedido do outro
    # trocando o número (IDOR, juiz de segurança). O código é aleatório.
    codigo: Mapped[str] = mapped_column(
        String(32), unique=True, default=lambda: secrets.token_urlsafe(12)
    )
    # Cancelamento: quando o cliente cancelou e se o hub já confirmou o aviso.
    cancelado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancelamento_hub: Mapped[str] = mapped_column(String(20), default="", server_default="")
    # Quando o hub confirmou. Um cálculo de estoque feito antes disto não conhecia esta venda.
    confirmado_hub_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    itens: Mapped[list["LojaPedidoItem"]] = relationship(
        back_populates="pedido", order_by="LojaPedidoItem.id", cascade="all, delete-orphan"
    )

    @property
    def numero(self) -> str:
        return f"LOJA-{self.id:06d}"


class LojaPedidoItem(Base):
    __tablename__ = "loja_pedido_itens"

    id: Mapped[int] = mapped_column(primary_key=True)
    pedido_id: Mapped[int] = mapped_column(
        ForeignKey("loja_pedidos.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(60), index=True)
    nome: Mapped[str] = mapped_column(String(200))
    quantidade: Mapped[int] = mapped_column(Integer)
    preco: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    pedido: Mapped[LojaPedido] = relationship(back_populates="itens")
