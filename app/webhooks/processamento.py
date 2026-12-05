"""O que o worker faz com cada aviso: RELÊ o estado atual na API, em vez de confiar no
conteúdo e na ordem dos avisos. Assim, avisos atrasados, fora de ordem ou repetidos
levam sempre ao mesmo resultado: o estado que o ERP tem agora."""

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.erp.base import ErpClient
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


def _concluir_avisos(session: Session, avisos: list[WebhookEvento], status: str, detalhe: str):
    if avisos:
        session.execute(
            update(WebhookEvento)
            .where(WebhookEvento.id.in_([a.id for a in avisos]))
            .values(status=status, detalhe=detalhe)
        )


def atualizar_pedido(session: Session, erp: ErpClient, erp_pedido_id: int) -> str:
    avisos = avisos_da_chave(session, f"pedido:{erp_pedido_id}")
    atual = erp.obter_pedido_venda(erp_pedido_id)
    numero_loja = (atual or {}).get("numeroLoja") or ""

    condicoes = [Pedido.erp_pedido_id == erp_pedido_id]
    if numero_loja:
        condicoes.append((Pedido.origem == ORIGEM_LOJA) & (Pedido.id_externo == numero_loja))
    pedido = session.scalars(select(Pedido).where(or_(*condicoes))).first()

    if pedido is None:
        detalhe = "Pedido não veio do hub (criado direto no Bling ou por outro canal)"
        _concluir_avisos(session, avisos, "ignorado", detalhe)
        return detalhe

    if atual is None:
        registrar_evento(
            session, pedido, "excluido_no_erp", f"Pedido {erp_pedido_id} não existe mais"
        )
        detalhe = "Pedido excluído no ERP"
    else:
        situacao = (atual.get("situacao") or {}).get("id")
        criado = any(a.evento.endswith(".created") for a in avisos)
        tipo = "confirmado_no_erp" if criado else "atualizado_no_erp"
        # Eco: o próprio hub criou este pedido. Só registra; nunca vira um pedido novo.
        registrar_evento(session, pedido, tipo, f"Aviso do ERP (situação {situacao})")
        detalhe = f"Linha do tempo do pedido {pedido.id} atualizada"
    _concluir_avisos(session, avisos, "processado", detalhe)
    return detalhe


def sincronizar_estoque(session: Session, erp: ErpClient, produto_id: int) -> str:
    avisos = avisos_da_chave(session, f"estoque:{produto_id}")
    saldos = erp.obter_saldos([produto_id])
    if not saldos:
        detalhe = f"Produto {produto_id} sem saldo no ERP (excluído?)"
    else:
        # Etapa 6: aplicar este saldo no estoque da loja.
        detalhe = f"Saldo atual no ERP: {saldos[0].saldo_fisico}"
    _concluir_avisos(session, avisos, "processado", detalhe)
    return detalhe
