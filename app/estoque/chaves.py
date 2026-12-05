"""Nomes das tarefas e chaves de estoque/preço (sem dependências: evita import circular)."""

TAREFA_RECALCULAR_ESTOQUE = "recalcular_estoque"
TAREFA_RECALCULAR_PRECO = "recalcular_preco"


def chave_estoque_sku(sku: str) -> str:
    return f"estoque:sku:{sku}"


def chave_estoque_id(erp_produto_id: int) -> str:
    return f"estoque:id:{erp_produto_id}"


def chave_preco_id(erp_produto_id: int) -> str:
    return f"preco:id:{erp_produto_id}"
