import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.db import database_is_up
from app.logs import silenciar_health
from app.metricas import MedirApi, descarregar_em_segundo_plano
from app.routes import bling_auth, estoque, fila, pedidos, reconciliacao, webhooks


@asynccontextmanager
async def ciclo_de_vida(_app: FastAPI):
    parar = threading.Event()
    descarga = descarregar_em_segundo_plano(parar)
    yield
    parar.set()
    descarga.join(timeout=5)  # grava o que sobrou antes de desligar


app = FastAPI(title="Hub de integração Bling", version="0.3.0", lifespan=ciclo_de_vida)
app.add_middleware(MedirApi)
app.include_router(bling_auth.router)
app.include_router(pedidos.router)
app.include_router(fila.router)
app.include_router(webhooks.router)
app.include_router(estoque.router)
app.include_router(reconciliacao.router)
silenciar_health()


@app.get("/health")
def health() -> JSONResponse:
    db_ok = database_is_up()
    body = {
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "unreachable",
        "erp_backend": get_settings().erp_backend,
    }
    return JSONResponse(body, status_code=200 if db_ok else 503)
