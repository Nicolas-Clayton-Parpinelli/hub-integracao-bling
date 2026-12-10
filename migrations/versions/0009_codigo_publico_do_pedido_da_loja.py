"""código aleatório no endereço público do pedido da loja (fim do IDOR por id sequencial)

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-11 00:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("loja_pedidos", sa.Column("codigo", sa.String(length=32), nullable=True))
    # Pedidos antigos ganham um código aleatório também.
    op.execute(
        "UPDATE loja_pedidos SET codigo = md5(random()::text || id::text) WHERE codigo IS NULL"
    )
    op.alter_column("loja_pedidos", "codigo", nullable=False)
    op.create_unique_constraint("loja_pedidos_codigo_key", "loja_pedidos", ["codigo"])


def downgrade() -> None:
    op.drop_constraint("loja_pedidos_codigo_key", "loja_pedidos", type_="unique")
    op.drop_column("loja_pedidos", "codigo")
