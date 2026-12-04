import logging


class _SemHealth(logging.Filter):
    """Tira do log de acesso as chamadas a /health (o Docker faz uma a cada 5 s)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/health" not in record.getMessage()


def silenciar_health() -> None:
    logging.getLogger("uvicorn.access").addFilter(_SemHealth())
