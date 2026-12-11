"""Nomes das tarefas de estoque/preço (sem dependências: evita import circular).
O formato das chaves fica em app.fila.chaves."""

from app.fila.chaves import chave_estoque_id, chave_estoque_sku, chave_preco_id

__all__ = ["chave_estoque_id", "chave_estoque_sku", "chave_preco_id"]

TAREFA_RECALCULAR_ESTOQUE = "recalcular_estoque"
TAREFA_RECALCULAR_PRECO = "recalcular_preco"
