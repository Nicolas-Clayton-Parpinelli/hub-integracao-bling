from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.db import database_is_up
from app.logs import silenciar_health
from app.routes import bling_auth, estoque, fila, pedidos, reconciliacao, webhooks

app = FastAPI(title="Hub de integração Bling", version="0.2.0")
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
