import json
import logging
from decimal import Decimal

import httpx2
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.loja.models import LojaPedido, LojaPedidoItem, LojaProduto
from app.pedidos.assinatura import assinar

log = logging.getLogger(__name__)

CATALOGO_INICIAL = [
    # Mesmos SKUs do Bling falso e da conta de teste do Bling real.
    ("TESTE-CAM-P", "Camiseta Teste P", Decimal("49.90"), 12),
    ("TESTE-CANECA", "Caneca Teste 300ml", Decimal("34.50"), 25),
    ("TESTE-BONE", "Bone Teste Preto", Decimal("59.00"), 0),
]


class CheckoutInvalido(Exception):
    pass


def semear_catalogo(session: Session) -> None:
    if session.scalar(select(LojaProduto.id).limit(1)) is not None:
        return
    for sku, nome, preco, estoque in CATALOGO_INICIAL:
        session.add(LojaProduto(sku=sku, nome=nome, preco=preco, estoque=estoque))
    session.commit()


def fechar_pedido(
    session: Session, quantidades: dict[str, int], nome: str, email: str, documento: str
) -> LojaPedido:
    """Baixa o estoque e cria o pedido numa transação só.
    Os produtos ficam travados (FOR UPDATE): duas compras simultâneas do último item
    não conseguem vender o mesmo item duas vezes."""
    quantidades = {sku: q for sku, q in quantidades.items() if q > 0}
    if not quantidades:
        raise CheckoutInvalido("Escolha pelo menos um produto.")
    if len(nome.strip()) < 2:
        raise CheckoutInvalido("Informe o seu nome.")
    # Os mesmos limites das colunas e do hub: sem isso, um nome longo passava aqui e o hub
    # recusava com 422, deixando o pedido preso como "falhou".
    if len(nome.strip()) > 120:
        raise CheckoutInvalido("Nome muito longo (até 120 caracteres).")
    if len(email.strip()) > 160:
        raise CheckoutInvalido("E-mail muito longo (até 160 caracteres).")
    documento = "".join(c for c in documento if c.isdigit())
    if documento and len(documento) != 11:
        raise CheckoutInvalido("CPF deve ter 11 dígitos.")

    produtos = {
        p.sku: p
        for p in session.scalars(
            select(LojaProduto)
            .where(LojaProduto.sku.in_(quantidades))
            .order_by(LojaProduto.sku)  # trava sempre na mesma ordem: sem deadlock
            .with_for_update()
        )
    }
    pedido = LojaPedido(
        cliente_nome=nome.strip(),
        cliente_email=email.strip(),
        cliente_documento=documento,
        total=Decimal(0),
    )
    for sku, qtd in quantidades.items():
        produto = produtos.get(sku)
        if produto is None:
            raise CheckoutInvalido(f"Produto {sku} não existe.")
        if produto.estoque < qtd:
            raise CheckoutInvalido(f"Só temos {produto.estoque} unidade(s) de {produto.nome}.")
        produto.estoque -= qtd
        pedido.itens.append(
            LojaPedidoItem(sku=sku, nome=produto.nome, quantidade=qtd, preco=produto.preco)
        )
        pedido.total += produto.preco * qtd
    session.add(pedido)
    session.commit()
    return pedido


def payload_para_o_hub(pedido: LojaPedido) -> dict:
    return {
        "id_externo": pedido.numero,
        "cliente": {
            "nome": pedido.cliente_nome,
            "email": pedido.cliente_email,
            "documento": pedido.cliente_documento,
        },
        "itens": [
            {
                "sku": i.sku,
                "descricao": i.nome,
                "quantidade": i.quantidade,
                "preco_unitario": str(i.preco),
            }
            for i in pedido.itens
        ],
    }


def enviar_ao_hub(session: Session, pedido: LojaPedido, transport=None) -> None:
    """Manda o pedido ao hub com assinatura HMAC. Se o hub não responder, o pedido
    fica como falha_envio e pode ser reenviado (o hub ignora duplicados)."""
    s = get_settings()
    if not s.loja_webhook_secret:
        log.error("LOJA_WEBHOOK_SECRET não configurado: pedido %s não enviado", pedido.numero)
        pedido.envio_hub = "falha_envio"
        session.commit()
        return
    corpo = json.dumps(payload_para_o_hub(pedido), ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", **assinar(s.loja_webhook_secret, corpo)}
    try:
        with httpx2.Client(transport=transport, timeout=15) as client:
            resp = client.post(s.hub_webhook_url, content=corpo, headers=headers)
        ok = resp.status_code in (200, 202)  # 404 aqui é endereço errado: fica para reenviar
        if not ok:
            log.warning("Hub recusou o pedido %s: HTTP %s", pedido.numero, resp.status_code)
    except httpx2.TransportError as exc:
        log.warning("Hub fora do ar ao enviar %s: %s", pedido.numero, exc)
        ok = False
    if ok:
        pedido.envio_hub = "enviado"
        pedido.hub_pedido_id = resp.json().get("pedido_id")
        # clock_timestamp(): o instante da confirmação. now() seria o início da transação,
        # e o pedido pareceria confirmado antes de um cálculo que não o contou.
        pedido.confirmado_hub_em = func.clock_timestamp()
    else:
        pedido.envio_hub = "falha_envio"
    session.commit()


def avisar_cancelamento(session: Session, pedido: LojaPedido, transport=None) -> None:
    """Avisa o hub que o pedido foi cancelado (assinatura com contexto próprio). Se o hub não
    responder, fica "falha" e o botão manda de novo; o hub ignora aviso repetido."""
    s = get_settings()
    corpo = json.dumps({"id_externo": pedido.numero}).encode()
    headers = {
        "Content-Type": "application/json",
        **assinar(s.loja_webhook_secret, corpo, contexto="loja->hub cancelamento"),
    }
    try:
        with httpx2.Client(transport=transport, timeout=15) as client:
            resp = client.post(f"{s.hub_webhook_url}/cancelamentos", content=corpo, headers=headers)
        ok = resp.status_code in (200, 202, 404)  # 404: o pedido nunca chegou ao hub
    except httpx2.TransportError as exc:
        log.warning("Hub fora do ar ao cancelar %s: %s", pedido.numero, exc)
        ok = False
    pedido.cancelamento_hub = "enviado" if ok else "falha"
    session.commit()


def cancelar(session: Session, pedido: LojaPedido) -> None:
    """Cancela na loja: devolve os itens à vitrine e avisa o hub (que cancela no ERP).
    Pedido que nunca chegou ao hub só é cancelado aqui."""
    # Trava a linha: dois cliques em "Cancelar" ao mesmo tempo devolveriam os itens duas vezes.
    session.refresh(pedido, with_for_update={"key_share": True})
    if pedido.cancelado_em is None:
        pedido.cancelado_em = func.now()
        for item in sorted(pedido.itens, key=lambda i: i.sku):  # mesma ordem do checkout
            produto = session.scalars(
                select(LojaProduto).where(LojaProduto.sku == item.sku).with_for_update()
            ).first()
            if produto is not None:
                produto.estoque += item.quantidade
        session.commit()
    else:
        session.rollback()  # solta a trava
    # Avisa mesmo se o envio "falhou": a resposta pode ter se perdido com o pedido já no hub.
    if pedido.cancelamento_hub != "enviado":
        avisar_cancelamento(session, pedido)
