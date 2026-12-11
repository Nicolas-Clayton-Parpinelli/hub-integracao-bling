"""O que o worker faz com cada aviso: RELÊ o estado atual na API, em vez de confiar no
conteúdo e na ordem dos avisos. Assim, avisos atrasados, fora de ordem ou repetidos
levam sempre ao mesmo resultado: o estado que o ERP tem agora."""

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.erp.base import ErpClient
from app.estoque.chaves import TAREFA_RECALCULAR_ESTOQUE, chave_estoque_sku
from app.fila import chaves, fila
from app.models import Pedido, WebhookEvento
from app.pedidos.servico import ORIGEM_LOJA, registrar_evento


def avisos_da_chave(session: Session, chave: str) -> list[WebhookEvento]:
    """Avisos que esta execução atende. Os que chegarem durante a execução ganham
    outra tarefa (o índice da fila só agrupa as pendentes) e não entram aqui."""
    return list(
        session.scalars(
            select(WebhookEvento).where(
                WebhookEvento.chave == chave,
                WebhookEvento.status.in_(("enfileirado", "agrupado")),
            )
        )
    )


def concluir_avisos(session: Session, avisos: list[WebhookEvento], status: str, detalhe: str):
    if avisos:
        session.execute(
            update(WebhookEvento)
            .where(WebhookEvento.id.in_([a.id for a in avisos]))
            .values(status=status, detalhe=detalhe)
        )


def atualizar_pedido(session: Session, erp: ErpClient, erp_pedido_id: int) -> str:
    avisos = avisos_da_chave(session, chaves.chave_pedido(erp_pedido_id))
    atual = erp.obter_pedido_venda(erp_pedido_id)
    numero_loja = (atual or {}).get("numeroLoja") or ""

    condicoes = [Pedido.erp_pedido_id == erp_pedido_id]
    if numero_loja:
        condicoes.append((Pedido.origem == ORIGEM_LOJA) & (Pedido.id_externo == numero_loja))
    pedido = session.scalars(select(Pedido).where(or_(*condicoes))).first()

    if pedido is None:
        detalhe = "Pedido não veio do hub (criado direto no Bling ou por outro canal)"
        concluir_avisos(session, avisos, "ignorado", detalhe)
        return detalhe

    if atual is None:
        registrar_evento(
            session, pedido, "excluido_no_erp", f"Pedido {erp_pedido_id} não existe mais"
        )
        detalhe = "Pedido excluído no ERP"
    else:
        situacao = (atual.get("situacao") or {}).get("id")
        pedido.erp_situacao_id = situacao
        criado = any(a.evento.endswith(".created") for a in avisos)
        tipo = "confirmado_no_erp" if criado else "atualizado_no_erp"
        # Eco: o próprio hub criou este pedido. Só registra; nunca vira um pedido novo.
        registrar_evento(session, pedido, tipo, f"Aviso do ERP (situação {situacao})")
        detalhe = f"Linha do tempo do pedido {pedido.id} atualizada"
    # A situação decide se o pedido ainda reserva estoque: recalcula os SKUs dele.
    for sku in sorted({i["sku"] for i in pedido.itens}):  # ordem fixa: sem deadlock
        fila.enfileirar(session, TAREFA_RECALCULAR_ESTOQUE, chave=chave_estoque_sku(sku))
    concluir_avisos(session, avisos, "processado", detalhe)
    return detalhe


def _tipo_da_chave(chave: str) -> str | None:
    from app.estoque.chaves import TAREFA_RECALCULAR_PRECO
    from app.webhooks.recebimento import TAREFA_ATUALIZAR_PEDIDO

    return {
        "pedido": TAREFA_ATUALIZAR_PEDIDO,
        "estoque": TAREFA_RECALCULAR_ESTOQUE,
        "preco": TAREFA_RECALCULAR_PRECO,
    }.get(chaves.prefixo(chave))


def varrer_agrupados(session: Session, idade_s: int = 120) -> int:
    """Corrige a corrida do ADR 0004: o aviso foi agrupado a uma tarefa que o worker pegou antes
    de o aviso ser gravado, e ninguém mais vai atendê-lo. O dado já está certo (a releitura viu o
    estado atual), mas o aviso ficaria 'agrupado' para sempre. Sem tarefa viva para a chave,
    enfileira de novo: a releitura é idempotente e marca o aviso como processado.

    Tarefa morta conta como viva: reprocessá-la já atende o aviso."""
    from datetime import UTC, datetime, timedelta

    from app.models import Tarefa

    limite = datetime.now(UTC) - timedelta(seconds=idade_s)
    viva = (
        select(Tarefa.id)
        .where(
            Tarefa.chave == WebhookEvento.chave,
            Tarefa.status.in_(("pendente", "executando", "morta")),
        )
        .exists()
    )
    chaves = session.scalars(
        select(WebhookEvento.chave)
        .where(
            WebhookEvento.status == "agrupado",
            WebhookEvento.chave.is_not(None),
            WebhookEvento.recebido_em < limite,
            ~viva,
        )
        .distinct()
    ).all()
    criadas = 0
    for chave in chaves:
        tipo = _tipo_da_chave(chave)
        if tipo and fila.enfileirar(session, tipo, chave=chave):
            criadas += 1
    return criadas
