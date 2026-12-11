"""Formato das chaves das tarefas, num lugar só: quem monta e quem lê usam as mesmas funções.

A chave diz sobre o que a tarefa trabalha e serve para agrupar repetições (um único recálculo
pendente por SKU, por exemplo). Antes, cada executor fazia o próprio `split(":")`; uma mudança
de formato num lado quebrava o outro em silêncio. Aqui, chave fora do formato vira
`ChaveInvalida` (erro permanente: a tarefa morre e aparece no painel, não fica tentando).

O SKU é sempre a última parte e pode ter ":" (o Bling aceita), por isso só ele é "o resto".
"""

from dataclasses import dataclass


class ChaveInvalida(ValueError):
    pass


def _inteiro(texto: str, chave: str) -> int:
    if not texto.isdigit():
        raise ChaveInvalida(f"chave {chave!r}: esperava um número, veio {texto!r}")
    return int(texto)


def _partes(chave: str, prefixo: str, quantas: int) -> list[str]:
    partes = chave.split(":", quantas - 1)
    if len(partes) != quantas or partes[0] != prefixo or not all(partes):
        raise ChaveInvalida(f"chave {chave!r} fora do formato {prefixo}:…")
    return partes


# --- pedido (aviso do ERP sobre um pedido) ----------------------------------------------


def chave_pedido(erp_pedido_id: int) -> str:
    return f"pedido:{int(erp_pedido_id)}"


def ler_chave_pedido(chave: str) -> int:
    return _inteiro(_partes(chave, "pedido", 2)[1], chave)


# --- estoque e preço ------------------------------------------------------------------


def chave_estoque_sku(sku: str) -> str:
    return f"estoque:sku:{sku}"


def chave_estoque_id(erp_produto_id: int) -> str:
    return f"estoque:id:{int(erp_produto_id)}"


@dataclass(frozen=True)
class AlvoDoEstoque:
    sku: str | None = None
    erp_produto_id: int | None = None


def ler_chave_estoque(chave: str) -> AlvoDoEstoque:
    _, tipo, valor = _partes(chave, "estoque", 3)
    if tipo == "sku":
        return AlvoDoEstoque(sku=valor)
    if tipo == "id":
        return AlvoDoEstoque(erp_produto_id=_inteiro(valor, chave))
    raise ChaveInvalida(f"chave {chave!r}: tipo {tipo!r} desconhecido (sku ou id)")


def chave_preco_id(erp_produto_id: int) -> str:
    return f"preco:id:{int(erp_produto_id)}"


def ler_chave_preco(chave: str) -> int:
    _, tipo, valor = _partes(chave, "preco", 3)
    if tipo != "id":
        raise ChaveInvalida(f"chave {chave!r}: preço só por id do ERP")
    return _inteiro(valor, chave)


# --- reconciliação ----------------------------------------------------------------------


def chave_rodada(execucao_id: int) -> str:
    return f"reconciliacao:{int(execucao_id)}"


def ler_chave_rodada(chave: str) -> int:
    return _inteiro(_partes(chave, "reconciliacao", 2)[1], chave)


def chave_sku_da_rodada(execucao_id: int, sku: str) -> str:
    return f"{chave_rodada(execucao_id)}:{sku}"


def ler_chave_sku_da_rodada(chave: str) -> tuple[int, str]:
    _, execucao, sku = _partes(chave, "reconciliacao", 3)
    return _inteiro(execucao, chave), sku


def prefixo(chave: str) -> str:
    return chave.split(":", 1)[0]
