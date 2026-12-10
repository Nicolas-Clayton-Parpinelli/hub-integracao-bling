"""métricas por minuto e endpoint (painel de saúde)

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-10 18:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

FAIXAS = [
    "ate_50ms",
    "ate_100ms",
    "ate_250ms",
    "ate_500ms",
    "ate_1000ms",
    "ate_2500ms",
    "ate_5000ms",
    "acima",
]


def upgrade() -> None:
    op.create_table(
        "metricas_minuto",
        sa.Column("minuto", sa.DateTime(timezone=True), nullable=False),
        sa.Column("origem", sa.String(length=20), nullable=False),
        sa.Column("endpoint", sa.String(length=120), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("qtd", sa.Integer(), nullable=False),
        sa.Column("soma_ms", sa.Float(), nullable=False),
        sa.Column("max_ms", sa.Float(), nullable=False),
        *[sa.Column(f, sa.Integer(), nullable=False) for f in FAIXAS],
        sa.PrimaryKeyConstraint("minuto", "origem", "endpoint", "status"),
    )


def downgrade() -> None:
    op.drop_table("metricas_minuto")
