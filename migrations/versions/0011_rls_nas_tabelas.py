"""RLS ligado em todas as tabelas do schema public (juiz de banco, rodada 2).

No Supabase, o schema public é exposto pela API REST (PostgREST) para quem tem a chave
"anon", que é pública por natureza. Sem RLS, essa API leria erp_tokens, pedidos (CPF e
e-mail) e loja_pedidos. Com RLS ligado e nenhuma política, a API não vê nada; o hub conecta
como dono das tabelas, e o dono não é filtrado pelo RLS (sem FORCE), então nada muda para ele.

Tabela nova precisa ligar o RLS na própria migração: tests/test_banco.py confere.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

_TODAS = """
    SELECT format('%I.%I', schemaname, tablename) FROM pg_tables WHERE schemaname = 'public'
"""


def upgrade() -> None:
    op.execute(f"""
        DO $$
        DECLARE t text;
        BEGIN
            FOR t IN {_TODAS} LOOP
                EXECUTE 'ALTER TABLE ' || t || ' ENABLE ROW LEVEL SECURITY';
            END LOOP;
        END $$;
    """)


def downgrade() -> None:
    op.execute(f"""
        DO $$
        DECLARE t text;
        BEGIN
            FOR t IN {_TODAS} LOOP
                EXECUTE 'ALTER TABLE ' || t || ' DISABLE ROW LEVEL SECURITY';
            END LOOP;
        END $$;
    """)
