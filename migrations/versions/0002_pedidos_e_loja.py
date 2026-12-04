"""pedidos, eventos, caches do ERP e tabelas da loja

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-04 13:54:12.327507
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "clientes_erp",
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("chave", sa.String(length=160), nullable=False),
        sa.Column("erp_contato_id", sa.BigInteger(), nullable=False),
        sa.PrimaryKeyConstraint("provider", "chave"),
    )
    op.create_table(
        "loja_pedidos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cliente_nome", sa.String(length=120), nullable=False),
        sa.Column("cliente_email", sa.String(length=160), nullable=False),
        sa.Column("cliente_documento", sa.String(length=14), nullable=False),
        sa.Column("total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("envio_hub", sa.String(length=20), nullable=False),
        sa.Column("hub_pedido_id", sa.Integer(), nullable=True),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "loja_produtos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sku", sa.String(length=60), nullable=False),
        sa.Column("nome", sa.String(length=200), nullable=False),
        sa.Column("preco", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("estoque", sa.Integer(), nullable=False),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sku"),
    )
    op.create_table(
        "pedidos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("origem", sa.String(length=30), nullable=False),
        sa.Column("id_externo", sa.String(length=60), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("cliente_nome", sa.String(length=120), nullable=False),
        sa.Column("cliente_email", sa.String(length=160), nullable=False),
        sa.Column("cliente_documento", sa.String(length=14), nullable=False),
        sa.Column("itens", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("erp_pedido_id", sa.BigInteger(), nullable=True),
        sa.Column("ultimo_erro", sa.Text(), nullable=True),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("origem", "id_externo", name="uq_pedido_origem_externo"),
    )
    op.create_table(
        "produtos_erp",
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("codigo", sa.String(length=60), nullable=False),
        sa.Column("erp_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("provider", "codigo"),
    )
    op.create_table(
        "loja_pedido_itens",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("pedido_id", sa.Integer(), nullable=False),
        sa.Column("sku", sa.String(length=60), nullable=False),
        sa.Column("nome", sa.String(length=200), nullable=False),
        sa.Column("quantidade", sa.Integer(), nullable=False),
        sa.Column("preco", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.ForeignKeyConstraint(["pedido_id"], ["loja_pedidos.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "pedido_eventos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("pedido_id", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(length=30), nullable=False),
        sa.Column("detalhe", sa.Text(), nullable=False),
        sa.Column(
            "criado_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(["pedido_id"], ["pedidos.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_pedido_eventos_pedido_id"), "pedido_eventos", ["pedido_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_pedido_eventos_pedido_id"), table_name="pedido_eventos")
    op.drop_table("pedido_eventos")
    op.drop_table("loja_pedido_itens")
    op.drop_table("produtos_erp")
    op.drop_table("pedidos")
    op.drop_table("loja_produtos")
    op.drop_table("loja_pedidos")
    op.drop_table("clientes_erp")
