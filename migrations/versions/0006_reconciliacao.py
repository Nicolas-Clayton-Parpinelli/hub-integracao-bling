"""reconciliação diária: rodadas e divergências

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-10 14:10:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reconciliacao_execucoes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("origem", sa.String(length=20), nullable=False),
        sa.Column("data", sa.Date(), nullable=False),
        sa.Column("pedida_por", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("skus", sa.Integer(), nullable=True),
        sa.Column(
            "criada_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_reconciliacao_agendada_por_dia",
        "reconciliacao_execucoes",
        ["data"],
        unique=True,
        postgresql_where=sa.text("origem = 'agendada'"),
    )
    op.create_table(
        "divergencias",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("execucao_id", sa.Integer(), nullable=False),
        sa.Column("sku", sa.String(length=60), nullable=False),
        sa.Column("campo", sa.String(length=20), nullable=False),
        sa.Column("valor_loja", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("valor_esperado", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("origem_provavel", sa.String(length=40), nullable=False, server_default=""),
        sa.Column("acao", sa.String(length=20), nullable=False),
        sa.Column("detalhe", sa.Text(), nullable=False, server_default=""),
        sa.Column("decidido_por", sa.String(length=120), nullable=False, server_default=""),
        sa.Column("decidido_em", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "criada_em", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["execucao_id"], ["reconciliacao_execucoes.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("execucao_id", "sku", "campo"),
    )
    op.create_index("ix_divergencias_execucao_id", "divergencias", ["execucao_id"])
    op.create_index("ix_divergencias_sku", "divergencias", ["sku"])


def downgrade() -> None:
    op.drop_table("divergencias")
    op.drop_index("uq_reconciliacao_agendada_por_dia", table_name="reconciliacao_execucoes")
    op.drop_table("reconciliacao_execucoes")
