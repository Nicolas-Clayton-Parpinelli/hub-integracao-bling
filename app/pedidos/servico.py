"""Regras do pedido: registrar o que veio da loja e enviar ao ERP.

O webhook só registra o pedido e enfileira a tarefa (na mesma transação). Quem chama
enviar_ao_erp é o worker da fila, que cuida das novas tentativas.
"""

from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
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
from app.estoque.chaves import TAREFA_RECALCULAR_ESTOQUE, chave_estoque_sku
from app.fila import fila
from app.models import ClienteErp, Pedido, PedidoEvento, ProdutoErp
from app.pedidos.schemas import PedidoLoja

ORIGEM_LOJA = "loja"
FUSO_DA_LOJA = ZoneInfo("America/Sao_Paulo")
TAREFA_ENVIAR_PEDIDO = "enviar_pedido"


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
        status="na_fila",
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
    # Mesma transação do pedido: ou os dois existem, ou nenhum (padrão outbox).
    fila.enfileirar(session, TAREFA_ENVIAR_PEDIDO, pedido.id)
    # A venda muda o disponível desses SKUs: recalcula (agrupa se já houver um esperando).
    # Isto também fecha a corrida em que um cálculo antigo chega à loja depois da venda.
    for sku in {i.sku for i in dados.itens}:
        fila.enfileirar(session, TAREFA_RECALCULAR_ESTOQUE, chave=chave_estoque_sku(sku))
    return pedido, True


def _produto_no_erp(session: Session, erp: ErpClient, sku: str) -> int:
    provider = bling_oauth.provider()
    cache = session.get(ProdutoErp, (provider, sku))
    if cache:
        return cache.erp_id
    produto = erp.buscar_produto_por_codigo(sku)
    if produto is None:
        raise SkuNaoEncontrado(sku)
    # ON CONFLICT: dois workers podem descobrir o mesmo SKU ao mesmo tempo.
    session.execute(
        insert(ProdutoErp)
        .values(provider=provider, codigo=sku, erp_id=produto.id)
        .on_conflict_do_nothing()
    )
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
    # Se outro worker gravou o mesmo cliente primeiro, vale o dele (o contato extra criado
    # agora fica sem uso no ERP; acontece só na corrida e não afeta pedidos).
    session.execute(
        insert(ClienteErp)
        .values(provider=provider, chave=chave, erp_contato_id=contato_id)
        .on_conflict_do_nothing()
    )
    return session.scalar(
        select(ClienteErp.erp_contato_id).where(
            ClienteErp.provider == provider, ClienteErp.chave == chave
        )
    )


def classificar_erro(exc: Exception) -> str:
    """Decide o que a fila faz com a falha:
    - 'limite' (429) e 'temporario' (5xx, rede, erro inesperado): tentar de novo com espera;
    - 'permanente' (SKU inexistente, dado recusado): fila de mortos, precisa de alguém;
    - 'login' (sem token válido): problema da conta inteira, pausa sem gastar tentativa."""
    if isinstance(exc, ErpRateLimited):
        return "limite"
    if isinstance(exc, ErpAuthError):
        return "login"
    if isinstance(exc, SkuNaoEncontrado | ErpRequestError):
        return "permanente"
    if isinstance(exc, ErpUnavailable):
        return "temporario"
    from app.canal.loja import CanalError, CanalIndisponivel  # loja: mesmo critério

    if isinstance(exc, CanalIndisponivel):
        return "temporario"
    if isinstance(exc, CanalError):
        return "permanente"
    return "temporario"


def enviar_ao_erp(session: Session, pedido: Pedido, erp: ErpClient, tentativa: int = 1) -> int:
    """Cria o pedido no ERP e devolve o id. Erros sobem para a fila decidir.

    Antes de criar, procura no ERP um pedido com o mesmo número da loja: se uma
    tentativa anterior criou o pedido e só a resposta se perdeu (timeout), não duplica."""
    if pedido.status == "enviado" and pedido.erp_pedido_id:
        return pedido.erp_pedido_id
    registrar_evento(session, pedido, "enviando", f"tentativa {tentativa}")

    existente = erp.buscar_pedido_por_numero_loja(pedido.id_externo)
    if existente:
        _marcar_enviado(
            session,
            pedido,
            existente,
            f"Pedido {existente} já existia no ERP (resposta anterior perdida)",
        )
        return existente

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
        contato_id, itens, numero_loja=pedido.id_externo, data=_data_do_pedido(pedido)
    )
    _marcar_enviado(session, pedido, erp_id, f"Pedido {erp_id} criado no ERP")
    return erp_id


def _data_do_pedido(pedido: Pedido) -> str:
    """Data em que o cliente comprou, no horário de Brasília. Com date.today() o contêiner
    (em UTC) mandaria pedidos das 21h às 23h59 com a data do dia seguinte."""
    return pedido.criado_em.astimezone(FUSO_DA_LOJA).date().isoformat()


def _marcar_enviado(session: Session, pedido: Pedido, erp_id: int, detalhe: str) -> None:
    pedido.status = "enviado"
    pedido.erp_pedido_id = erp_id
    pedido.ultimo_erro = None
    registrar_evento(session, pedido, "enviado", detalhe)
