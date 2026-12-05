"""webhooks recebidos e chave da fila

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-05 13:59:41.804000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "webhook_eventos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("company_id", sa.String(length=64), nullable=False),
        sa.Column("event_id", sa.String(length=100), nullable=False),
        sa.Column("evento", sa.String(length=60), nullable=False),
        sa.Column("data_evento", sa.String(length=40), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("chave", sa.String(length=80), nullable=True),
        sa.Column("detalhe", sa.Text(), nullable=False),
        sa.Column("duplicatas", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "recebido_em",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("ultima_duplicata_em", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "company_id", "event_id", name="uq_webhook_evento"),
    )
    op.create_index(
        "ix_webhook_eventos_chave_status", "webhook_eventos", ["chave", "status"], unique=False
    )
    op.add_column("tarefas", sa.Column("chave", sa.String(length=80), nullable=True))
    op.create_index(
        "uq_tarefa_pendente_por_chave",
        "tarefas",
        ["tipo", "chave"],
        unique=True,
        postgresql_where=sa.text("status = 'pendente' AND chave IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_tarefa_pendente_por_chave",
        table_name="tarefas",
        postgresql_where=sa.text("status = 'pendente' AND chave IS NOT NULL"),
    )
    op.drop_column("tarefas", "chave")
    op.drop_index("ix_webhook_eventos_chave_status", table_name="webhook_eventos")
    op.drop_table("webhook_eventos")
