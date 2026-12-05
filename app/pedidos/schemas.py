from decimal import Decimal

from pydantic import BaseModel, Field, field_validator


class ClienteLoja(BaseModel):
    nome: str = Field(min_length=2, max_length=120)
    email: str = Field(default="", max_length=160)
    documento: str = Field(default="", max_length=14)

    @field_validator("documento")
    @classmethod
    def so_numeros(cls, v: str) -> str:
        v = "".join(c for c in v if c.isdigit())
        if v and len(v) not in (11, 14):
            raise ValueError("CPF/CNPJ deve ter 11 ou 14 dígitos")
        return v


class ItemLoja(BaseModel):
    sku: str = Field(min_length=1, max_length=60)
    descricao: str = Field(min_length=1, max_length=200)
    quantidade: Decimal = Field(gt=0)
    preco_unitario: Decimal = Field(ge=0)


class PedidoLoja(BaseModel):
    """Formato do webhook que a loja manda ao hub quando um pedido é fechado."""

    id_externo: str = Field(min_length=1, max_length=60)
    cliente: ClienteLoja
    itens: list[ItemLoja] = Field(min_length=1)

    @property
    def total(self) -> Decimal:
        return sum((i.quantidade * i.preco_unitario for i in self.itens), Decimal(0))


__all__ = ["ClienteLoja", "ItemLoja", "PedidoLoja"]
