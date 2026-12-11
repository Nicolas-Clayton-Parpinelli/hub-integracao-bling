"""Regras do banco que valem para todas as tabelas."""

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_engine


def test_todas_as_tabelas_tem_rls_ligado(session):
    """Sem RLS, a API REST do Supabase leria tokens e dados de cliente com a chave pública.
    Uma tabela nova sem `ENABLE ROW LEVEL SECURITY` na migração falha aqui."""
    with Session(get_engine()) as s:
        sem_rls = s.scalars(
            text(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind = 'r' AND NOT c.relrowsecurity"
                " ORDER BY 1"
            )
        ).all()
    assert sem_rls == []


def test_o_hub_continua_lendo_e_gravando_com_rls(session):
    """O hub conecta como dono das tabelas: o RLS (sem FORCE) não o filtra."""
    with Session(get_engine()) as s:
        forcado = s.scalars(
            text(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind = 'r' AND c.relforcerowsecurity"
            )
        ).all()
        assert forcado == []
