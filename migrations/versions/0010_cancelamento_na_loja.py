"""cancelamento de pedido na loja

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-11 01:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "loja_pedidos", sa.Column("cancelado_em", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "loja_pedidos",
        sa.Column("cancelamento_hub", sa.String(length=20), nullable=False, server_default=""),
    )


def downgrade() -> None:
    op.drop_column("loja_pedidos", "cancelamento_hub")
    op.drop_column("loja_pedidos", "cancelado_em")
