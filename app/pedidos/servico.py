"""Regras do pedido: registrar o que veio da loja e enviar ao ERP.

O webhook só registra o pedido e enfileira a tarefa (na mesma transação). Quem chama
enviar_ao_erp é o worker da fila, que cuida das novas tentativas.
"""

from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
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
from app.models import ClienteErp, Pedido, PedidoEvento, ProdutoErp, Tarefa
from app.pedidos.schemas import PedidoLoja

ORIGEM_LOJA = "loja"
FUSO_DA_LOJA = ZoneInfo("America/Sao_Paulo")
TAREFA_ENVIAR_PEDIDO = "enviar_pedido"
TAREFA_CANCELAR_NO_ERP = "cancelar_pedido_no_erp"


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
    for sku in sorted({i.sku for i in dados.itens}):  # ordem fixa: sem deadlock entre pedidos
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
    """Contato do cliente no ERP, nesta ordem: cache local, busca no ERP pelo CPF (cliente que
    já existe lá, de outro canal) e, só então, criação. Sem a busca, um CPF já cadastrado
    voltava como erro de validação e o pedido pago ia para a fila de mortos (juiz 3)."""
    provider = bling_oauth.provider()
    chave = pedido.cliente_documento or pedido.cliente_email.lower() or f"pedido:{pedido.id}"
    cache = session.get(ClienteErp, (provider, chave))
    if cache:
        return cache.erp_contato_id
    contato_id = None
    if pedido.cliente_documento:
        contato_id = erp.buscar_contato_por_documento(pedido.cliente_documento)
    if contato_id is None:
        contato_id = erp.criar_contato(
            Cliente(pedido.cliente_nome, pedido.cliente_email, pedido.cliente_documento)
        )
    # Grava o vínculo numa transação própria, já: se esta tentativa falhar depois (ao criar o
    # pedido), a próxima reaproveita o contato em vez de criar outro (juiz 8). Se outro worker
    # gravou primeiro, vale o dele.
    with Session(session.get_bind()) as propria:
        propria.execute(
            insert(ClienteErp)
            .values(provider=provider, chave=chave, erp_contato_id=contato_id)
            .on_conflict_do_nothing()
        )
        propria.commit()
        return propria.scalar(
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
    from app.fila.chaves import ChaveInvalida

    if isinstance(exc, SkuNaoEncontrado | ErpRequestError | ChaveInvalida):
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
    if pedido.status == "cancelado":
        registrar_evento(session, pedido, "envio_cancelado", "Cancelado na loja antes de ir ao ERP")
        return None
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
    # Relê com trava: o cancelamento pode ter chegado enquanto o pedido era criado no ERP.
    # Nesse caso ele continua "cancelado" (a tarefa de cancelamento cancela lá também).
    session.refresh(pedido, with_for_update={"key_share": True})
    pedido.erp_pedido_id = erp_id
    if pedido.status == "cancelado":
        registrar_evento(
            session,
            pedido,
            "criado_depois_do_cancelamento",
            f"Pedido {erp_id} criado no ERP depois do cancelamento: será cancelado lá também",
        )
        return
    pedido.status = "enviado"
    pedido.ultimo_erro = None
    registrar_evento(session, pedido, "enviado", detalhe)


class PedidoNaoEncontrado(Exception):
    pass


def cancelar_pedido_da_loja(session: Session, id_externo: str) -> tuple[Pedido, bool]:
    """A loja cancelou. A reserva sai na hora (pedido "cancelado" não reserva) e a tarefa
    cancela no ERP. Devolve (pedido, novo); repetir o aviso não faz nada de novo."""
    pedido = session.scalars(
        select(Pedido)
        .where(Pedido.origem == ORIGEM_LOJA, Pedido.id_externo == id_externo)
        .with_for_update(key_share=True)  # NO KEY UPDATE: não espera o FK do envio
    ).first()
    if pedido is None:
        raise PedidoNaoEncontrado(id_externo)
    if pedido.status == "cancelado":
        return pedido, False
    anterior = pedido.status
    pedido.status = "cancelado"
    registrar_evento(session, pedido, "cancelado_na_loja", f"Estava '{anterior}'")
    # Envio que ainda nem começou: não vai mais. O que estiver executando termina e o
    # cancelamento no ERP espera por ele (ver cancelar_no_erp).
    session.execute(
        update(Tarefa)
        .where(
            Tarefa.pedido_id == pedido.id,
            Tarefa.tipo == TAREFA_ENVIAR_PEDIDO,
            Tarefa.status.in_(("pendente", "morta")),
        )
        .values(status="concluida", ultimo_erro="pedido cancelado na loja")
    )
    fila.enfileirar(session, TAREFA_CANCELAR_NO_ERP, pedido.id)
    for sku in sorted({i["sku"] for i in pedido.itens}):
        fila.enfileirar(session, TAREFA_RECALCULAR_ESTOQUE, chave=chave_estoque_sku(sku))
    return pedido, True


class EnvioEmAndamento(ErpUnavailable):
    """O envio ao ERP ainda está rodando: cancelar depois que ele terminar (tenta de novo)."""


def cancelar_no_erp(session: Session, pedido: Pedido, erp: ErpClient) -> str:
    enviando = session.scalar(
        select(func.count())
        .select_from(Tarefa)
        .where(
            Tarefa.pedido_id == pedido.id,
            Tarefa.tipo == TAREFA_ENVIAR_PEDIDO,
            Tarefa.status == "executando",
        )
    )
    if enviando:
        raise EnvioEmAndamento("o pedido ainda está sendo enviado ao ERP")
    # O id pode não estar gravado (resposta perdida): procura pelo número da loja.
    erp_id = pedido.erp_pedido_id or erp.buscar_pedido_por_numero_loja(pedido.id_externo)
    if erp_id is None:
        detalhe = "Nunca chegou ao ERP: nada a cancelar lá"
    else:
        situacao = get_settings().erp_situacao_cancelado
        erp.mudar_situacao_pedido(erp_id, situacao)
        pedido.erp_pedido_id, pedido.erp_situacao_id = erp_id, situacao
        detalhe = f"Pedido {erp_id} cancelado no ERP (situação {situacao})"
    registrar_evento(session, pedido, "cancelado_no_erp", detalhe)
    return detalhe
