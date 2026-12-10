"""Contrato entre o hub e qualquer ERP.

O resto do sistema só conhece esta interface. Trocar o Bling falso pelo real
(ou por outro ERP no futuro) é trocar a implementação, não o código que a usa.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class Produto:
    id: int
    codigo: str
    nome: str
    preco: Decimal


@dataclass(frozen=True)
class SaldoEstoque:
    produto_id: int
    saldo_fisico: Decimal
    saldo_virtual: Decimal


@dataclass(frozen=True)
class Cliente:
    nome: str
    email: str = ""
    documento: str = ""  # CPF só com números; vazio se a loja não pediu


@dataclass(frozen=True)
class ItemPedido:
    produto_id: int
    codigo: str
    descricao: str
    quantidade: Decimal
    valor: Decimal


@dataclass(frozen=True)
class Deposito:
    id: int
    descricao: str
    padrao: bool


class ErpError(Exception):
    """Erro genérico do ERP."""


class ErpAuthError(ErpError):
    """Sem token, token inválido ou refresh recusado. Exige novo login."""


class ErpRateLimited(ErpError):
    """429: limite de requisições. Tentar de novo mais tarde, com espera."""


class ErpUnavailable(ErpError):
    """5xx ou falha de rede. Tentar de novo mais tarde."""


class ErpRequestError(ErpError):
    """4xx que não adianta repetir (dados inválidos, recurso inexistente)."""

    def __init__(self, status: int, body: object):
        super().__init__(f"ERP recusou a requisição (HTTP {status})")
        self.status = status
        self.body = body


class ErpClient(ABC):
    @abstractmethod
    def listar_produtos(self, pagina: int = 1, limite: int = 100) -> list[Produto]: ...

    @abstractmethod
    def obter_saldos(self, produto_ids: list[int]) -> list[SaldoEstoque]: ...

    @abstractmethod
    def listar_depositos(self) -> list[Deposito]: ...

    @abstractmethod
    def buscar_produto_por_codigo(self, codigo: str) -> Produto | None: ...

    @abstractmethod
    def criar_contato(self, cliente: Cliente) -> int: ...

    @abstractmethod
    def buscar_contato_por_documento(self, documento: str) -> int | None:
        """Contato que já existe no ERP com este CPF/CNPJ (de outro canal, por exemplo)."""

    @abstractmethod
    def mudar_situacao_pedido(self, pedido_id: int, situacao_id: int) -> None:
        """Ex.: cancelar o pedido no ERP."""

    @abstractmethod
    def obter_produto(self, produto_id: int) -> Produto | None:
        """Produto atual no ERP (código e preço), ou None se não existe mais."""

    @abstractmethod
    def obter_pedido_venda(self, pedido_id: int) -> dict | None:
        """Estado atual do pedido no ERP (resumo cru), ou None se não existe mais."""

    @abstractmethod
    def buscar_pedido_por_numero_loja(self, numero_loja: str) -> int | None:
        """Id do pedido no ERP com esse número da loja, ou None.
        Usado antes de criar: se uma tentativa anterior criou o pedido mas a resposta
        se perdeu (timeout), a nova tentativa encontra o pedido em vez de duplicar."""

    @abstractmethod
    def criar_pedido_venda(
        self, contato_id: int, itens: list[ItemPedido], numero_loja: str, data: str
    ) -> int: ...
