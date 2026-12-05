"""fila de tarefas

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-05 13:09:16.430262
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tarefas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("tipo", sa.String(length=40), nullable=False),
        sa.Column("pedido_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="pendente", nullable=False),
        sa.Column("tentativas", sa.Integer(), server_default="0", nullable=False),
        sa.Column("execucao", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "proxima_execucao",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("lease_ate", sa.DateTime(timezone=True), nullable=True),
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
        sa.ForeignKeyConstraint(["pedido_id"], ["pedidos.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tarefas_fila", "tarefas", ["status", "proxima_execucao"], unique=False)
    op.create_index(
        "uq_tarefa_ativa_por_pedido",
        "tarefas",
        ["tipo", "pedido_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pendente', 'executando')"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_tarefa_ativa_por_pedido",
        table_name="tarefas",
        postgresql_where=sa.text("status IN ('pendente', 'executando')"),
    )
    op.drop_index("ix_tarefas_fila", table_name="tarefas")
    op.drop_table("tarefas")
