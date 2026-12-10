"""Métricas por endpoint: quantas chamadas, quantos erros e quanto tempo levaram.

Três origens: 'api' (o que chega ao hub), o ERP ('bling' ou 'bling-falso') e 'loja'.
Registrar nunca pode atrasar nem derrubar uma requisição (o Bling dá 5 s para o webhook):
cada processo soma em memória e descarrega no Postgres a cada ~10 s, num balde por minuto.
O contra está no ADR 0007: se o processo cair, perde até uma janela de descarga.
"""

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db import get_engine
from app.models import MetricaMinuto

log = logging.getLogger(__name__)

# Limites das faixas de tempo (ms). O p95 do painel é "a faixa onde cai o 95º percentil".
FAIXAS_MS = (50, 100, 250, 500, 1000, 2500, 5000)
COLUNAS_FAIXA = [f"ate_{f}ms" for f in FAIXAS_MS] + ["acima"]
MAX_CHAVES = 5000  # teto do buffer: rotas inesperadas não podem comer a memória

_NUMERO = re.compile(r"/\d+(?=/|$)")


def normalizar_caminho(caminho: str) -> str:
    """'/pedidos/vendas/123/situacoes/9' vira '/pedidos/vendas/{id}/situacoes/{id}'."""
    return _NUMERO.sub("/{id}", caminho.split("?", 1)[0])


@dataclass
class _Soma:
    qtd: int = 0
    soma_ms: float = 0.0
    max_ms: float = 0.0
    faixas: list[int] = field(default_factory=lambda: [0] * len(COLUNAS_FAIXA))


def _faixa(ms: float) -> int:
    for i, limite in enumerate(FAIXAS_MS):
        if ms <= limite:
            return i
    return len(FAIXAS_MS)


class Coletor:
    def __init__(self) -> None:
        self._trava = threading.Lock()
        self._somas: dict[tuple, _Soma] = {}
        self.descartadas = 0

    def registrar(self, origem: str, endpoint: str, status: int, ms: float) -> None:
        """status: código HTTP, ou 0 quando não houve resposta (rede, tempo esgotado)."""
        try:
            minuto = datetime.now(UTC).replace(second=0, microsecond=0)
            chave = (minuto, origem, endpoint[:120], int(status))
            with self._trava:
                soma = self._somas.get(chave)
                if soma is None:
                    if len(self._somas) >= MAX_CHAVES:
                        self.descartadas += 1
                        return
                    soma = self._somas[chave] = _Soma()
                soma.qtd += 1
                soma.soma_ms += ms
                soma.max_ms = max(soma.max_ms, ms)
                soma.faixas[_faixa(ms)] += 1
        except Exception:  # métrica nunca derruba quem está medindo
            log.exception("falha ao registrar métrica")

    def descarregar(self) -> int:
        """Grava o que acumulou. Soma ao que já existe no balde (outro processo pode ter gravado
        no mesmo minuto). Em erro, devolve as somas ao buffer para a próxima tentativa."""
        with self._trava:
            somas, self._somas = self._somas, {}
        if not somas:
            return 0
        try:
            with Session(get_engine()) as s:
                for (minuto, origem, endpoint, status), soma in somas.items():
                    valores = dict(
                        minuto=minuto,
                        origem=origem,
                        endpoint=endpoint,
                        status=status,
                        qtd=soma.qtd,
                        soma_ms=soma.soma_ms,
                        max_ms=soma.max_ms,
                        **dict(zip(COLUNAS_FAIXA, soma.faixas, strict=True)),
                    )
                    stmt = insert(MetricaMinuto).values(**valores)
                    tabela = MetricaMinuto.__table__.c
                    somar = {
                        c: tabela[c] + stmt.excluded[c] for c in ["qtd", "soma_ms", *COLUNAS_FAIXA]
                    }
                    somar["max_ms"] = func.greatest(tabela.max_ms, stmt.excluded.max_ms)
                    s.execute(
                        stmt.on_conflict_do_update(
                            index_elements=["minuto", "origem", "endpoint", "status"], set_=somar
                        )
                    )
                s.commit()
        except Exception:
            log.exception("falha ao gravar métricas; ficam para a próxima descarga")
            with self._trava:
                for chave, soma in somas.items():
                    atual = self._somas.setdefault(chave, _Soma())
                    atual.qtd += soma.qtd
                    atual.soma_ms += soma.soma_ms
                    atual.max_ms = max(atual.max_ms, soma.max_ms)
                    atual.faixas = [a + b for a, b in zip(atual.faixas, soma.faixas, strict=True)]
            return 0
        return len(somas)


COLETOR = Coletor()


class Cronometro:
    """with Cronometro('bling', 'GET /produtos') as c: ...; c.status = resp.status_code"""

    def __init__(self, origem: str, endpoint: str):
        self.origem, self.endpoint, self.status = origem, endpoint, 0

    def __enter__(self):
        self._inicio = time.perf_counter()
        return self

    def __exit__(self, *_):
        ms = (time.perf_counter() - self._inicio) * 1000
        COLETOR.registrar(self.origem, self.endpoint, self.status, ms)
        return False


def descarregar_em_segundo_plano(
    parar: threading.Event, intervalo_s: float = 10
) -> threading.Thread:
    def laco():
        while not parar.wait(intervalo_s):
            COLETOR.descarregar()
        COLETOR.descarregar()  # o que sobrou ao desligar

    t = threading.Thread(target=laco, name="metricas", daemon=True)
    t.start()
    return t


def apagar_antigas(session: Session, dias: int = 7) -> int:
    limite = datetime.now(UTC) - timedelta(days=dias)
    return session.execute(delete(MetricaMinuto).where(MetricaMinuto.minuto < limite)).rowcount


IGNORAR_NA_API = ("/painel", "/health", "/saude", "/static")


class MedirApi:
    """Middleware ASGI: mede cada requisição que chega ao hub, rotulada pelo modelo da rota
    ('/pedidos/{pedido_id}', não '/pedidos/42'). O painel e o /health ficam de fora para a
    atualização automática da tela não dominar os números."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith(IGNORAR_NA_API):
            return await self.app(scope, receive, send)
        inicio = time.perf_counter()
        status = {"codigo": 500}

        async def enviar(mensagem):
            if mensagem["type"] == "http.response.start":
                status["codigo"] = mensagem["status"]
            await send(mensagem)

        try:
            await self.app(scope, receive, enviar)
        finally:
            rota = scope.get("route")
            modelo = getattr(rota, "path", None) or "(rota inexistente)"
            ms = (time.perf_counter() - inicio) * 1000
            COLETOR.registrar("api", f"{scope['method']} {modelo}", status["codigo"], ms)
