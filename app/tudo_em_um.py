"""Deploy de serviço único (ADR 0008): hub + worker + loja + Bling falso num processo.

No plano grátis do Render só web services rodam de graça, e as 750 horas do mês são do
workspace inteiro (os outros projetos dividem as mesmas horas). Um serviço só gasta horas uma
vez e acorda uma vez. No compose (local e CI) tudo continua separado, como num sistema real.

    /               hub (API, painel, webhooks)
    /loja           loja de exemplo
    /bling-falso    simulador da API v3 do Bling

O hub fala com a loja e com o Bling falso pelo loopback (127.0.0.1), sem sair da máquina.
"""

import logging
import os
import threading
from contextlib import AsyncExitStack, asynccontextmanager

from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount

from app.config import get_settings
from app.db import get_engine
from app.erp import bling_oauth, token_store
from app.fila import worker
from app.loja import main as loja
from app.main import app as hub
from app.main import ciclo_de_vida as ciclo_do_hub
from app.mock_bling import main as bling_falso
from app.protecao import Protecao

log = logging.getLogger("tudo_em_um")


def conferir_producao() -> None:
    """Em produção, não sobe com segredo fraco, cookie sem HTTPS ou banco local."""
    s = get_settings()
    if s.ambiente != "producao":
        return
    problemas = s.problemas_de_producao()
    if problemas:
        raise RuntimeError("Configuração insegura para a internet: " + "; ".join(problemas))


# Tudo que descreve o "mundo" da demonstração. As métricas ficam: são do hub, não do mundo.
TABELAS_DA_DEMO = (
    "erp_tokens, oauth_states, webhook_eventos, estoque_sincronizado, tarefas, pedidos,"
    " pedido_eventos, produtos_erp, clientes_erp, loja_produtos, loja_pedidos,"
    " loja_pedido_itens, reconciliacao_execucoes, divergencias"
)


def recomecar_demo() -> None:
    """O Bling falso vive na memória e volta ao estado inicial a cada vez que o serviço sobe
    (no Render grátis, toda vez que acorda). Se o banco do hub lembrasse pedidos e login que o
    simulador esqueceu, a demonstração ficaria incoerente. Então, só com o Bling falso e
    DEMO_RECOMECAR_AO_SUBIR=true: zera o mundo da demo e conecta o hub ao simulador."""
    s = get_settings()
    if s.erp_backend != "mock" or not s.demo_recomecar_ao_subir:
        return
    with get_engine().begin() as conexao:
        conexao.execute(text(f"TRUNCATE {TABELAS_DA_DEMO} RESTART IDENTITY CASCADE"))
    estado = bling_falso.app.state.estado
    with estado.trava:
        emitidos = estado.emitir_tokens()
    with Session(get_engine()) as sessao:
        token_store.salvar(
            sessao,
            bling_oauth.provider(),
            token_store.Tokens(
                access_token=emitidos["access_token"],
                refresh_token=emitidos["refresh_token"],
                expires_at=token_store.calcular_expiracao(emitidos["expires_in"]),
            ),
        )
        sessao.commit()
    log.info("demonstração recomeçada: banco zerado e hub conectado ao Bling falso")


@asynccontextmanager
async def ciclo_de_vida(_app):
    conferir_producao()
    recomecar_demo()
    parar = threading.Event()
    async with AsyncExitStack() as pilha:
        # Apps montados não rodam o próprio lifespan: chamamos cada um aqui.
        await pilha.enter_async_context(ciclo_do_hub(hub))
        await pilha.enter_async_context(loja.ciclo_de_vida(loja.app))
        await pilha.enter_async_context(bling_falso.ciclo_de_vida(bling_falso.app))
        fila = threading.Thread(target=worker.rodar, args=(parar,), name="worker", daemon=True)
        fila.start()
        log.info("serviço único no ar: hub, worker, loja e Bling falso")
        try:
            yield
        finally:
            parar.set()  # termina a tarefa atual e sai, como no SIGTERM do worker separado
            fila.join(timeout=30)


class SoComBlingFalso:
    """O simulador só responde quando o hub usa o Bling falso. Com o Bling real, /bling-falso
    some (404): não fica um simulador aberto ao lado da integração de verdade."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and get_settings().erp_backend != "mock":
            await send({"type": "http.response.start", "status": 404, "headers": []})
            await send({"type": "http.response.body", "body": b""})
            return
        await self.app(scope, receive, send)


app = Starlette(
    middleware=[Middleware(Protecao)],
    routes=[
        Mount("/loja", app=loja.app),
        Mount("/bling-falso", app=SoComBlingFalso(bling_falso.app)),
        Mount("/", app=hub),
    ],
    lifespan=ciclo_de_vida,
)


def principal() -> None:  # pragma: no cover - usado só no start command do Render
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")), proxy_headers=True)


if __name__ == "__main__":  # pragma: no cover
    principal()
