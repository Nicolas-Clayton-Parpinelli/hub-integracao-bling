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
