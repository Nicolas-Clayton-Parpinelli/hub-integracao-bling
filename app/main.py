from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.db import database_is_up

app = FastAPI(title="Hub de integração Bling", version="0.1.0")


@app.get("/health")
def health() -> JSONResponse:
    db_ok = database_is_up()
    body = {
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "unreachable",
        "erp_backend": get_settings().erp_backend,
    }
    return JSONResponse(body, status_code=200 if db_ok else 503)
