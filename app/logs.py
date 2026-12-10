import logging


class _SemHealth(logging.Filter):
    """Tira do log de acesso as chamadas a /health (o Docker faz uma a cada 5 s)."""

    def filter(self, record: logging.LogRecord) -> bool:
        return "/health" not in record.getMessage()


def silenciar_health() -> None:
    logging.getLogger("uvicorn.access").addFilter(_SemHealth())


def configurar_logs() -> None:
    """Formato único para os logs do app (hub, worker e serviço único). Sem isto, o uvicorn
    sozinho não mostrava os log.info do hub no compose (juiz 6). Não mexe se já configurado."""
    raiz = logging.getLogger()
    if raiz.handlers:
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
