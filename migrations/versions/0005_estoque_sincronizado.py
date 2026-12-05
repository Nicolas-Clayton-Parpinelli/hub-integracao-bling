"""estoque sincronizado e situação do pedido no ERP

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-05 14:34:38.785814
"""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "estoque_sincronizado",
        sa.Column("sku", sa.String(length=60), nullable=False),
        sa.Column("erp_produto_id", sa.BigInteger(), nullable=True),
        sa.Column("saldo_erp", sa.Numeric(precision=14, scale=3), nullable=True),
        sa.Column("reservas", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("disponivel", sa.Integer(), nullable=True),
        sa.Column("situacao", sa.String(length=30), nullable=False),
        sa.Column("detalhe", sa.Text(), nullable=False),
        sa.Column(
            "atualizado_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("sku"),
    )
    op.add_column("pedidos", sa.Column("erp_situacao_id", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("pedidos", "erp_situacao_id")
    op.drop_table("estoque_sincronizado")
