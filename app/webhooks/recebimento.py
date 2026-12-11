"""Recebe um aviso do ERP: confere a assinatura, grava uma vez só e enfileira a releitura.

Regra do Bling: só conta como entregue um 2xx em até 5 segundos. Qualquer outra resposta
faz o Bling tentar de novo por até 3 dias e, depois disso, DESATIVAR o webhook. Por isso:
- 401 só para assinatura errada (não veio do Bling);
- 5xx só se o banco cair (aí tentar de novo resolve);
- 2xx para todo o resto (duplicado, evento desconhecido, corpo malformado), com o motivo
  registrado. Repetir não conserta esses casos, e um erro faria o webhook ser desativado.
"""

import hashlib
import hmac
import json
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.erp import bling_oauth
from app.estoque.chaves import (
    TAREFA_RECALCULAR_ESTOQUE,
    TAREFA_RECALCULAR_PRECO,
    chave_estoque_id,
    chave_estoque_sku,
    chave_preco_id,
)
from app.fila import fila
from app.fila.chaves import chave_pedido
from app.models import ProdutoErp, WebhookEvento

PROVIDERS = ("bling", "bling-falso")
CABECALHO_ASSINATURA = "X-Bling-Signature-256"

TAREFA_ATUALIZAR_PEDIDO = "atualizar_pedido_do_erp"


def segredo_do_provider(provider: str) -> str:
    s = get_settings()
    return s.bling_client_secret if provider == "bling" else s.mock_bling_client_secret


def assinatura_valida(segredo: str, corpo: bytes, cabecalho: str) -> bool:
    """HMAC-SHA256 dos BYTES recebidos, com o client secret como chave, em hexadecimal
    com prefixo 'sha256='. Nunca recalcular sobre um JSON reformatado."""
    if not segredo or not cabecalho:
        return False
    esperado = "sha256=" + hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperado.encode(), cabecalho.strip().encode())


@dataclass(frozen=True)
class Resultado:
    evento_id: int
    novo: bool
    status: str


class SemIdDoRecurso(ValueError):
    """Evento que o hub trata, mas sem o ID onde esperávamos: formato diferente do previsto.
    Fica com status próprio ('sem_id') para aparecer na primeira entrega real (etapa 9)."""


def _chave_estoque(session: Session, erp_produto_id: int) -> str:
    """Uma chave por SKU (estoque:sku:X), achada só no banco (cache). Sem cache, usa o id;
    o worker descobre o SKU. Recalcular duas vezes não faz mal: o cálculo é idempotente."""
    sku = session.scalars(
        select(ProdutoErp.codigo).where(
            ProdutoErp.provider == bling_oauth.provider(), ProdutoErp.erp_id == erp_produto_id
        )
    ).first()
    return chave_estoque_sku(sku) if sku else chave_estoque_id(erp_produto_id)


def _alvo(session: Session, evento: str, dados: dict) -> tuple[str, str] | None:
    """Que recurso mudou: devolve (tipo de tarefa, chave) ou None se o evento não nos interessa.
    O conteúdo de 'data' só é usado para achar o ID; o estado é relido da API depois."""
    recurso = evento.split(".", 1)[0]
    if recurso == "order":
        pid = dados.get("id")
        if not pid:
            raise SemIdDoRecurso(f"'{evento}' sem 'data.id'")
        return TAREFA_ATUALIZAR_PEDIDO, chave_pedido(int(pid))
    if recurso in ("stock", "virtual_stock"):
        produto = dados.get("produto") or {}
        pid = (produto.get("id") if isinstance(produto, dict) else None) or dados.get("idProduto")
        if not pid:
            raise SemIdDoRecurso(f"'{evento}' sem 'data.produto.id' nem 'data.idProduto'")
        return TAREFA_RECALCULAR_ESTOQUE, _chave_estoque(session, int(pid))
    if recurso == "product":
        pid = dados.get("id")
        if not pid:
            raise SemIdDoRecurso(f"'{evento}' sem 'data.id'")
        return TAREFA_RECALCULAR_PRECO, chave_preco_id(int(pid))
    return None


def registrar(session: Session, provider: str, corpo: bytes) -> Resultado:
    """Grava o aviso (uma vez só) e, se for novo e útil, enfileira a releitura.
    Tudo na mesma transação de quem chamou."""
    try:
        envelope = json.loads(corpo)
        if not isinstance(envelope, dict):
            raise ValueError("não é um objeto JSON")
        event_id = str(envelope["eventId"])
        dados = envelope.get("data") or {}
        if not isinstance(dados, dict):
            raise ValueError("'data' não é um objeto")
        status, detalhe = "recebido", ""
    except (ValueError, KeyError, TypeError) as exc:
        envelope, dados = {"corpo_bruto": corpo.decode("utf-8", "replace")[:5000]}, {}
        event_id = "sem-id:" + hashlib.sha256(corpo).hexdigest()[:40]
        status, detalhe = "invalido", f"Corpo assinado, mas fora do formato: {exc}"

    company_id = str(envelope.get("companyId", ""))
    evento = str(envelope.get("event", ""))
    ativo = get_settings().erp().provider
    alvo = None
    if status == "recebido":
        if provider != ativo:
            status, detalhe = "ignorado", f"O ERP ativo no hub é '{ativo}'"
        else:
            try:
                alvo = _alvo(session, evento, dados)
                if alvo is None:
                    status, detalhe = "ignorado", "Evento sem tratamento nesta versão do hub"
            except (SemIdDoRecurso, TypeError, ValueError) as exc:
                alvo = None
                status = "sem_id"
                detalhe = f"Evento conhecido, mas o ID não está onde o hub espera: {exc}"

    novo_id = session.scalar(
        insert(WebhookEvento)
        .values(
            provider=provider,
            company_id=company_id,
            event_id=event_id,
            evento=evento,
            data_evento=str(envelope.get("date", "")),
            payload=envelope,
            status=status,
            chave=alvo[1] if alvo else None,
            detalhe=detalhe,
        )
        .on_conflict_do_nothing(constraint="uq_webhook_evento")
        .returning(WebhookEvento.id)
    )
    if novo_id is None:
        # Repetição do mesmo aviso: só conta. Nada é enfileirado de novo.
        existente = session.execute(
            update(WebhookEvento)
            .where(
                WebhookEvento.provider == provider,
                WebhookEvento.company_id == company_id,
                WebhookEvento.event_id == event_id,
            )
            .values(duplicatas=WebhookEvento.duplicatas + 1, ultima_duplicata_em=func.now())
            .returning(WebhookEvento.id, WebhookEvento.status)
        ).one()
        return Resultado(existente.id, False, existente.status)

    if alvo:
        tarefa = fila.enfileirar(session, alvo[0], chave=alvo[1])
        status = "enfileirado" if tarefa else "agrupado"
        session.execute(
            update(WebhookEvento)
            .where(WebhookEvento.id == novo_id)
            .values(
                status=status,
                detalhe="" if tarefa else "Já havia uma releitura deste recurso esperando na fila",
            )
        )
    return Resultado(novo_id, True, status)


def resumo(session: Session) -> dict:
    unicos, duplicatas = session.execute(
        select(func.count(), func.coalesce(func.sum(WebhookEvento.duplicatas), 0))
    ).one()
    por_status = dict(
        session.execute(
            select(WebhookEvento.status, func.count()).group_by(WebhookEvento.status)
        ).all()
    )
    return {
        "recebidos": unicos + duplicatas,
        "unicos": unicos,
        "descartados_por_duplicidade": duplicatas,
        "por_status": por_status,
    }
