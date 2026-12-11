import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import conferir_producao, get_settings
from app.db import database_is_up, get_engine
from app.logs import configurar_logs, silenciar_health
from app.metricas import MedirApi, descarregar_em_segundo_plano
from app.painel import dados as painel_dados
from app.painel import rotas as painel
from app.painel.sessao import PrecisaEntrar
from app.protecao import Protecao
from app.routes import bling_auth, estoque, fila, pedidos, reconciliacao, webhooks


@asynccontextmanager
async def ciclo_de_vida(_app: FastAPI):
    conferir_producao()  # também quando o hub sobe sozinho (Dockerfile), não só no serviço único
    parar = threading.Event()
    descarga = descarregar_em_segundo_plano(parar)
    yield
    parar.set()
    descarga.join(timeout=5)  # grava o que sobrou antes de desligar


app = FastAPI(title="Hub de integração Bling", version="0.3.0", lifespan=ciclo_de_vida)
app.add_middleware(MedirApi)
app.add_middleware(Protecao)  # por último = mais de fora
app.include_router(bling_auth.router)
app.include_router(pedidos.router)
app.include_router(fila.router)
app.include_router(webhooks.router)
app.include_router(estoque.router)
app.include_router(reconciliacao.router)
app.include_router(painel.router)


@app.exception_handler(PrecisaEntrar)
def mandar_entrar(_request: Request, _exc: PrecisaEntrar):
    return RedirectResponse("/painel/entrar", status_code=303)


silenciar_health()
configurar_logs()


@app.get("/health")
def health() -> JSONResponse:
    db_ok = database_is_up()
    body = {
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "unreachable",
        "erp_backend": get_settings().erp_backend,
    }
    return JSONResponse(body, status_code=200 if db_ok else 503)


@app.get("/saude")
def saude() -> JSONResponse:
    """Resumo para monitor externo: só níveis e contagens, sem nome de cliente nem token.
    Responde 503 quando algo está em 'problema', para um ping de uptime perceber."""
    try:
        with Session(get_engine()) as s:
            v = painel_dados.visao_geral(s)
    except SQLAlchemyError:
        # Banco fora: é o problema mais grave que existe aqui, e não um erro 500 do /saude.
        return JSONResponse({"nivel": "problema", "banco": "inacessivel"}, status_code=503)
    corpo = {
        "nivel": v["nivel"],
        "erp": {"conectado": v["erp"]["conectado"], "nivel": v["erp"]["nivel"]},
        "fila": {
            k: v["fila"][k]
            for k in (
                "prontas",
                "atrasadas",
                "esperando_nova_tentativa",
                "executando",
                "mortas",
                "nivel",
            )
        },
        "avisos": {"nivel": v["avisos"]["nivel"], "unicos": v["avisos"]["unicos"]},
        "reconciliacao": {
            "nivel": v["reconciliacao"]["nivel"],
            "pendentes": v["reconciliacao"]["pendentes"],
        },
        "endpoints_nivel": v["endpoints_nivel"],
    }
    return JSONResponse(corpo, status_code=503 if v["nivel"] == "problema" else 200)


PAGINA_INICIAL = (Path(__file__).parent / "pagina_inicial.html").read_text(encoding="utf-8")


# HEAD também: o Render e monitores testam o endereço com HEAD.
@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def pagina_inicial() -> HTMLResponse:
    return HTMLResponse(PAGINA_INICIAL)
