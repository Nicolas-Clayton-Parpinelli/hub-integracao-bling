"""Retenção: o que é histórico de trabalho já feito sai depois de um tempo (juízes 6 e 7).

Fica para sempre o que é registro do negócio: pedidos, a linha do tempo de cada um e as
decisões da reconciliação (quem aprovou o quê). Sai o rastro operacional:

- tarefas concluídas há mais de 7 dias (as mortas ficam até alguém reprocessar);
- avisos do ERP já tratados há mais de 30 dias (o payload JSONB é o que mais ocupa);
- métricas com mais de 7 dias (já era assim, em app/metricas.py).
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.models import Tarefa, WebhookEvento

TAREFAS_DIAS = 7
AVISOS_DIAS = 30
AVISOS_TRATADOS = ("processado", "ignorado", "invalido", "sem_id")


def limpar(session: Session, agora: datetime | None = None) -> dict:
    agora = agora or datetime.now(UTC)
    tarefas = session.execute(
        delete(Tarefa).where(
            Tarefa.status == "concluida",
            Tarefa.atualizado_em < agora - timedelta(days=TAREFAS_DIAS),
        )
    ).rowcount
    avisos = session.execute(
        delete(WebhookEvento).where(
            WebhookEvento.status.in_(AVISOS_TRATADOS),
            WebhookEvento.recebido_em < agora - timedelta(days=AVISOS_DIAS),
        )
    ).rowcount
    return {"tarefas": tarefas, "avisos": avisos}
