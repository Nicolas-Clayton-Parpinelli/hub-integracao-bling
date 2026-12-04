"""Regras do pedido: registrar o que veio da loja e enviar ao ERP.

Nesta etapa o envio é feito na hora (síncrono). Na etapa 4 ele passa para a fila
de tarefas, com novas tentativas; a função enviar_ao_erp continua a mesma.
"""

from datetime import date
from decimal import Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.erp import bling_oauth
from app.erp.base import (
    Cliente,
    ErpAuthError,
    ErpClient,
    ErpError,
    ErpRateLimited,
    ErpRequestError,
    ErpUnavailable,
    ItemPedido,
)
from app.models import ClienteErp, Pedido, PedidoEvento, ProdutoErp
from app.pedidos.schemas import PedidoLoja

ORIGEM_LOJA = "loja"


class SkuNaoEncontrado(ErpError):
    def __init__(self, sku: str):
        super().__init__(f"SKU {sku} não existe no ERP")
        self.sku = sku


def registrar_evento(session: Session, pedido: Pedido, tipo: str, detalhe: str = "") -> None:
    session.add(PedidoEvento(pedido_id=pedido.id, tipo=tipo, detalhe=detalhe))


def registrar_pedido_da_loja(session: Session, dados: PedidoLoja) -> tuple[Pedido, bool]:
    """Grava o pedido. Se o mesmo id_externo já chegou antes, devolve o existente
    (o banco garante isso com uma restrição UNIQUE, mesmo com duas chamadas ao mesmo tempo)."""
    pedido = Pedido(
        origem=ORIGEM_LOJA,
        id_externo=dados.id_externo,
        cliente_nome=dados.cliente.nome,
        cliente_email=dados.cliente.email,
        cliente_documento=dados.cliente.documento,
        itens=[i.model_dump(mode="json") for i in dados.itens],
        total=dados.total,
    )
    try:
        with session.begin_nested():
            session.add(pedido)
            session.flush()
    except IntegrityError:
        existente = (
            session.query(Pedido).filter_by(origem=ORIGEM_LOJA, id_externo=dados.id_externo).one()
        )
        return existente, False
    registrar_evento(
        session, pedido, "recebido", f"{len(dados.itens)} item(ns), total {dados.total}"
    )
    return pedido, True


def _produto_no_erp(session: Session, erp: ErpClient, sku: str) -> int:
    provider = bling_oauth.provider()
    cache = session.get(ProdutoErp, (provider, sku))
    if cache:
        return cache.erp_id
    produto = erp.buscar_produto_por_codigo(sku)
    if produto is None:
        raise SkuNaoEncontrado(sku)
    session.merge(ProdutoErp(provider=provider, codigo=sku, erp_id=produto.id))
    return produto.id


def _contato_no_erp(session: Session, erp: ErpClient, pedido: Pedido) -> int:
    provider = bling_oauth.provider()
    chave = pedido.cliente_documento or pedido.cliente_email.lower() or f"pedido:{pedido.id}"
    cache = session.get(ClienteErp, (provider, chave))
    if cache:
        return cache.erp_contato_id
    contato_id = erp.criar_contato(
        Cliente(pedido.cliente_nome, pedido.cliente_email, pedido.cliente_documento)
    )
    session.merge(ClienteErp(provider=provider, chave=chave, erp_contato_id=contato_id))
    return contato_id


def classificar_erro(exc: Exception) -> str:
    """'temporario' vale tentar de novo (etapa 4); 'permanente' precisa de alguém."""
    if isinstance(exc, ErpRateLimited | ErpUnavailable):
        return "temporario"
    if isinstance(exc, SkuNaoEncontrado | ErpRequestError | ErpAuthError):
        return "permanente"
    return "temporario"


def enviar_ao_erp(session: Session, pedido: Pedido, erp: ErpClient) -> None:
    if pedido.status == "enviado":
        return
    registrar_evento(session, pedido, "enviando")
    try:
        itens = [
            ItemPedido(
                produto_id=_produto_no_erp(session, erp, i["sku"]),
                codigo=i["sku"],
                descricao=i["descricao"],
                quantidade=Decimal(i["quantidade"]),
                valor=Decimal(i["preco_unitario"]),
            )
            for i in pedido.itens
        ]
        contato_id = _contato_no_erp(session, erp, pedido)
        erp_id = erp.criar_pedido_venda(
            contato_id, itens, numero_loja=pedido.id_externo, data=date.today().isoformat()
        )
    except ErpError as exc:
        pedido.status = "erro"
        pedido.ultimo_erro = str(exc)
        registrar_evento(session, pedido, f"erro_{classificar_erro(exc)}", str(exc))
        return
    pedido.status = "enviado"
    pedido.erp_pedido_id = erp_id
    pedido.ultimo_erro = None
    registrar_evento(session, pedido, "enviado", f"Pedido {erp_id} criado no ERP")
