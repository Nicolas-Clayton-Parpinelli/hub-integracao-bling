"""índices apontados na etapa 10 e o instante em que o hub confirmou cada venda da loja

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-10 23:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "loja_pedidos", sa.Column("confirmado_hub_em", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_index("ix_produtos_erp_erp_id", "produtos_erp", ["erp_id"])
    op.create_index("ix_pedidos_erp_pedido_id", "pedidos", ["erp_pedido_id"])
    op.create_index(
        "ix_pedidos_itens_gin",
        "pedidos",
        ["itens"],
        postgresql_using="gin",
        postgresql_ops={"itens": "jsonb_path_ops"},
    )
    op.create_index("ix_tarefas_chave", "tarefas", ["chave"])
    op.create_index("ix_loja_pedido_itens_pedido_id", "loja_pedido_itens", ["pedido_id"])
    op.create_index("ix_loja_pedido_itens_sku", "loja_pedido_itens", ["sku"])


def downgrade() -> None:
    op.drop_index("ix_loja_pedido_itens_sku", table_name="loja_pedido_itens")
    op.drop_index("ix_loja_pedido_itens_pedido_id", table_name="loja_pedido_itens")
    op.drop_index("ix_tarefas_chave", table_name="tarefas")
    op.drop_index("ix_pedidos_itens_gin", table_name="pedidos")
    op.drop_index("ix_pedidos_erp_pedido_id", table_name="pedidos")
    op.drop_index("ix_produtos_erp_erp_id", table_name="produtos_erp")
    op.drop_column("loja_pedidos", "confirmado_hub_em")
