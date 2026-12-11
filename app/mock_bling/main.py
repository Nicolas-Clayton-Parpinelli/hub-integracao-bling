"""Rotas do Bling falso. Seguem os caminhos, formatos e erros da API v3 do Bling.

Endereços extras, que o Bling real não tem (começam com _):
- GET/POST/DELETE /_caos   liga, consulta e desliga falhas (429, 500, lentidão, avisos repetidos)
- GET /_webhooks           últimas entregas de avisos e webhooks desativados
- POST /_webhooks/reativar reativa os webhooks desativados por falhas
- POST /_reset             volta aos dados iniciais
"""

import base64
import hmac
import os
import threading
import time
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation
from html import escape
from typing import Annotated
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.config import get_settings
from app.logs import silenciar_health
from app.mock_bling.estado import SITUACOES, Estado
from app.mock_bling.webhooks import Emissor

CLIENT_ID = os.getenv("MOCK_BLING_CLIENT_ID", "hub-local")
CLIENT_SECRET = os.getenv("MOCK_BLING_CLIENT_SECRET", "segredo-local")
REDIRECT_URI = os.getenv("MOCK_BLING_REDIRECT_URI", "http://localhost:8000/bling/callback")

WEBHOOK_URL = os.getenv("MOCK_BLING_WEBHOOK_URL", "")
# Com o simulador publicado, os botões de teste (/_caos, /_reset...) exigem este token.
ADMIN_TOKEN = os.getenv("MOCK_BLING_ADMIN_TOKEN", "")


def exigir_admin(x_admin_token: Annotated[str, Header()] = "") -> None:
    if not ADMIN_TOKEN:
        # No compose fica aberto para os testes; publicado, token vazio fecha (não abre).
        if get_settings().ambiente == "producao":
            raise HTTPException(401, "MOCK_BLING_ADMIN_TOKEN não configurado")
        return
    if not hmac.compare_digest(x_admin_token.encode(), ADMIN_TOKEN.encode()):
        raise HTTPException(401, "X-Admin-Token ausente ou errado")


AdminMock = Annotated[None, Depends(exigir_admin)]


@asynccontextmanager
async def ciclo_de_vida(app_: FastAPI):
    """Com MOCK_BLING_WEBHOOK_URL, uma thread entrega os avisos enquanto o simulador roda."""
    parar = threading.Event()
    if WEBHOOK_URL:
        app_.state.emissor = Emissor(lambda: app_.state.estado, WEBHOOK_URL, CLIENT_SECRET)
        threading.Thread(target=app_.state.emissor.rodar, args=(parar,), daemon=True).start()
    yield
    parar.set()


app = FastAPI(title="Bling falso (API v3)", version="0.1.0", lifespan=ciclo_de_vida)
PEDIDO_BAIXA_ESTOQUE = os.getenv("MOCK_BLING_PEDIDO_BAIXA_ESTOQUE", "false").lower() == "true"
app.state.estado = Estado(pedido_baixa_estoque=PEDIDO_BAIXA_ESTOQUE)
app.state.emissor = None
silenciar_health()


def estado(request: Request) -> Estado:
    return request.app.state.estado


EstadoDep = Annotated[Estado, Depends(estado)]
AuthHeader = Annotated[str | None, Header()]


def erro(status: int, tipo: str, mensagem: str, descricao: str = "", campos=None) -> JSONResponse:
    corpo = {"error": {"type": tipo, "message": mensagem, "description": descricao}}
    if campos:
        corpo["error"]["fields"] = campos
    return JSONResponse(corpo, status_code=status)


class ErroBling(Exception):
    def __init__(self, resposta: JSONResponse):
        self.resposta = resposta


@app.exception_handler(ErroBling)
def _tratar_erro_bling(_request, exc: ErroBling):
    return exc.resposta


@app.get("/health")
def health():
    return {"status": "ok", "servico": "bling-falso"}


# --- OAuth2 ---------------------------------------------------------------------

oauth = APIRouter(prefix="/Api/v3/oauth")


@oauth.get("/authorize", response_class=HTMLResponse)
def authorize(request: Request, response_type: str = "", client_id: str = "", state: str = ""):
    if response_type != "code" or client_id != CLIENT_ID:
        return HTMLResponse("<h1>Aplicativo inválido</h1>", status_code=400)
    # Tela de consentimento simples. O botão manda para /authorize/aprovar. O state vem da URL:
    # escapado, senão vira XSS refletido no simulador publicado.
    base = request.scope.get("root_path", "")
    return f"""<!doctype html><html lang="pt-br"><meta charset="utf-8">
<title>Bling falso — autorizar</title>
<body style="font-family:sans-serif;max-width:420px;margin:60px auto">
<h1>Bling falso</h1>
<p>O aplicativo <b>Hub de integração</b> quer acessar produtos, estoque e pedidos.</p>
<form method="post" action="{escape(base)}/Api/v3/oauth/authorize/aprovar">
<input type="hidden" name="state" value="{escape(state)}">
<button type="submit">Autorizar</button></form></body></html>"""


@oauth.post("/authorize/aprovar")
def aprovar(est: EstadoDep, state: Annotated[str, Form()] = ""):
    with est.trava:
        code = est.emitir_code()
    return RedirectResponse(f"{REDIRECT_URI}?{urlencode({'code': code, 'state': state})}", 302)


def _cliente_autenticado(authorization: str | None) -> bool:
    if not authorization or not authorization.startswith("Basic "):
        return False
    try:
        cid, _, segredo = base64.b64decode(authorization[6:]).decode().partition(":")
    except ValueError:
        return False
    return cid == CLIENT_ID and segredo == CLIENT_SECRET


@oauth.post("/token")
async def token(request: Request, est: EstadoDep, authorization: AuthHeader = None):
    form = await request.form()
    if "client_secret" in form or "client_id" in form:
        return erro(400, "invalid_request", "Credenciais não podem ir no corpo", "Use HTTP Basic")
    if not _cliente_autenticado(authorization):
        return erro(401, "invalid_client", "Cliente inválido")
    grant = form.get("grant_type")
    with est.trava:
        if grant == "authorization_code":
            if not est.consumir_code(str(form.get("code", ""))):
                return erro(400, "invalid_grant", "Code inválido, vencido ou já usado")
            return est.emitir_tokens()
        if grant == "refresh_token":
            novos = est.trocar_refresh(str(form.get("refresh_token", "")))
            if novos is None:
                return erro(400, "invalid_grant", "Refresh token inválido ou vencido")
            return novos
    return erro(400, "unsupported_grant_type", "grant_type não suportado")


app.include_router(oauth)


# --- API ------------------------------------------------------------------------


def autorizar(request: Request, authorization: AuthHeader = None) -> Estado:
    """Valida o Bearer, aplica o limite de 3 req/s e o modo caos, nesta ordem."""
    est = estado(request)
    with est.trava:
        token = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
        if not est.token_valido(token):
            raise ErroBling(
                erro(
                    401,
                    "invalid_token",
                    "invalid_token",
                    "The access token provided is invalid or expired",
                )
            )
        if not est.dentro_do_limite(token):
            raise ErroBling(
                erro(
                    429,
                    "TOO_MANY_REQUESTS",
                    "Limite de requisições atingido",
                    "Máximo de 3 por segundo",
                )
            )
        falha = est.sortear_falha()
        latencia = est.caos.latencia_ms
    if latencia:
        time.sleep(latencia / 1000)
    if falha == 429:
        raise ErroBling(
            erro(429, "TOO_MANY_REQUESTS", "Limite de requisições atingido", "Falha simulada")
        )
    if falha:
        raise ErroBling(erro(falha, "SERVER_ERROR", "Erro interno", "Falha simulada"))
    return est


api = APIRouter(prefix="/Api/v3")
Autorizado = Annotated[Estado, Depends(autorizar)]


def _pagina(itens: list, pagina: int, limite: int) -> list:
    limite = max(1, min(limite, 100))
    inicio = (max(pagina, 1) - 1) * limite
    return itens[inicio : inicio + limite]


def _nao_encontrado():
    return erro(
        404,
        "RESOURCE_NOT_FOUND",
        "Recurso não encontrado",
        "O recurso requisitado não foi encontrado.",
    )


def _validacao(mensagem: str, campos: list[dict]):
    return erro(400, "VALIDATION_ERROR", mensagem, "Verifique os campos.", campos)


@api.get("/produtos")
def listar_produtos(est: Autorizado, pagina: int = 1, limite: int = 100):
    with est.trava:
        # Igual ao Bling real: os mais novos primeiro.
        todos = [est.produto_com_estoque(pid) for pid in sorted(est.produtos, reverse=True)]
    return {"data": _pagina(todos, pagina, limite)}


@api.get("/produtos/{pid}")
def obter_produto(est: Autorizado, pid: int):
    with est.trava:
        if pid not in est.produtos:
            return _nao_encontrado()
        return {"data": est.produto_com_estoque(pid)}


class ProdutoIn(BaseModel):
    nome: str = Field(min_length=1)
    codigo: str = ""
    preco: float = 0
    tipo: str = "P"
    situacao: str = "A"
    formato: str = "S"


@api.post("/produtos", status_code=201)
def criar_produto(est: Autorizado, dados: ProdutoIn):
    with est.trava:
        if dados.codigo and any(p["codigo"] == dados.codigo for p in est.produtos.values()):
            return _validacao(
                "Não foi possível salvar o produto",
                [{"code": 1, "msg": "Já existe um produto com este código", "element": "codigo"}],
            )
        return {"data": {"id": est.criar_produto(dados.model_dump())}}


@api.get("/estoques/saldos")
def saldos(est: Autorizado, request: Request):
    ids = request.query_params.getlist("idsProdutos[]")
    if not ids:
        return _validacao(
            "Informe os produtos",
            [{"code": 2, "msg": "idsProdutos é obrigatório", "element": "idsProdutos"}],
        )
    dados = []
    with est.trava:
        for bruto in ids:
            pid = int(bruto)
            if pid not in est.produtos:
                continue
            deps = [
                {"id": dep, "saldoFisico": float(q), "saldoVirtual": float(q)}
                for (p, dep), q in est.saldos.items()
                if p == pid
            ]
            total = float(est.saldo_total(pid))
            dados.append(
                {
                    "produto": {"id": pid, "codigo": est.produtos[pid]["codigo"]},
                    "saldoFisicoTotal": total,
                    "saldoVirtualTotal": total,
                    "depositos": deps,
                }
            )
    return {"data": dados}


class Ref(BaseModel):
    id: int


class EstoqueIn(BaseModel):
    produto: Ref
    deposito: Ref
    operacao: str
    quantidade: float
    observacoes: str = ""


@api.post("/estoques", status_code=201)
def lancar_estoque(est: Autorizado, dados: EstoqueIn):
    with est.trava:
        if dados.produto.id not in est.produtos or dados.deposito.id not in est.depositos:
            return _nao_encontrado()
        if dados.operacao not in {"B", "E", "S"}:
            return _validacao(
                "Operação inválida", [{"code": 3, "msg": "Use B, E ou S", "element": "operacao"}]
            )
        try:
            qtd = Decimal(str(dados.quantidade))
        except InvalidOperation:
            qtd = Decimal(-1)
        if qtd < 0:
            return _validacao(
                "Quantidade inválida",
                [{"code": 4, "msg": "Quantidade negativa", "element": "quantidade"}],
            )
        mid = est.lancar_estoque(
            dados.produto.id, dados.deposito.id, dados.operacao, qtd, dados.observacoes
        )
    return {"data": {"id": mid}}


@api.get("/depositos")
def depositos(est: Autorizado):
    with est.trava:
        return {"data": list(est.depositos.values())}


@api.get("/contatos")
def contatos(est: Autorizado, pagina: int = 1, limite: int = 100, numeroDocumento: str = ""):  # noqa: N803
    with est.trava:
        todos = list(est.contatos.values())
        if numeroDocumento:
            todos = [c for c in todos if c.get("numeroDocumento") == numeroDocumento]
        return {"data": _pagina(todos, pagina, limite)}


class ContatoIn(BaseModel):
    nome: str = Field(min_length=1)
    tipo: str = "F"
    situacao: str = "A"
    numeroDocumento: str = ""
    email: str = ""


@api.post("/contatos", status_code=201)
def criar_contato(est: Autorizado, dados: ContatoIn):
    doc = dados.numeroDocumento
    if doc and (not doc.isdigit() or len(doc) not in (11, 14)):
        return _validacao(
            "Não foi possível salvar o contato",
            [{"code": 7, "msg": "CPF/CNPJ inválido", "element": "numeroDocumento"}],
        )
    with est.trava:
        return {"data": {"id": est.criar_contato(dados.model_dump())}}


@api.get("/pedidos/vendas")
def listar_pedidos(request: Request, est: Autorizado, pagina: int = 1, limite: int = 100):
    filtro = set(request.query_params.getlist("numerosLojas[]"))
    with est.trava:
        resumo = [
            {k: v for k, v in p.items() if k not in ("itens", "estoque_lancado")}
            for p in est.pedidos.values()
            if not filtro or p["numeroLoja"] in filtro
        ]
    return {"data": _pagina(sorted(resumo, key=lambda p: -p["id"]), pagina, limite)}


@api.patch("/pedidos/vendas/{pid}/situacoes/{situacao_id}", status_code=204)
def mudar_situacao(est: Autorizado, pid: int, situacao_id: int):
    with est.trava:
        if pid not in est.pedidos:
            return _nao_encontrado()
        if not est.mudar_situacao(pid, situacao_id):
            return _validacao(
                "Situação inválida",
                [{"code": 8, "msg": "Situação não existe", "element": "idSituacao"}],
            )
    return None


@api.get("/situacoes/modulos")
def situacoes_modulos(est: Autorizado):
    return {"data": [{"id": 98310, "nome": "Vendas", "descricao": "Pedidos de venda"}]}


@api.get("/situacoes/modulos/{modulo_id}")
def situacoes_do_modulo(est: Autorizado, modulo_id: int):
    if modulo_id != 98310:
        return _nao_encontrado()
    return {"data": [{"id": i, "nome": n, "idHerdado": 0, "cor": ""} for i, n in SITUACOES.items()]}


class ProdutoAlteracao(BaseModel):
    nome: str | None = None
    codigo: str | None = None
    preco: float | None = Field(None, ge=0)
    precoCusto: float | None = Field(None, ge=0)
    situacao: str | None = None


@api.put("/produtos/{pid}")
def alterar_produto(est: Autorizado, pid: int, dados: ProdutoAlteracao):
    with est.trava:
        if not est.alterar_produto(pid, dados.model_dump()):
            return _nao_encontrado()
        return {"data": {"id": pid}}


@api.get("/pedidos/vendas/{pid}")
def obter_pedido(est: Autorizado, pid: int):
    with est.trava:
        if pid not in est.pedidos:
            return _nao_encontrado()
        return {"data": {k: v for k, v in est.pedidos[pid].items() if k != "estoque_lancado"}}


class ItemIn(BaseModel):
    produto: Ref
    quantidade: float = Field(gt=0)
    valor: float = Field(ge=0)


class PedidoIn(BaseModel):
    contato: Ref
    itens: list[ItemIn] = Field(min_length=1)
    numeroLoja: str = ""
    data: str | None = None


@api.post("/pedidos/vendas", status_code=201)
def criar_pedido(est: Autorizado, dados: PedidoIn):
    with est.trava:
        campos = []
        if dados.contato.id not in est.contatos:
            campos.append({"code": 5, "msg": "Contato não encontrado", "element": "contato.id"})
        for n, item in enumerate(dados.itens):
            if item.produto.id not in est.produtos:
                campos.append(
                    {
                        "code": 6,
                        "msg": "Produto não encontrado",
                        "element": f"itens[{n}].produto.id",
                    }
                )
        if campos:
            return _validacao("Não foi possível salvar o pedido de venda", campos)
        pid = est.criar_pedido(dados.model_dump())
    return {"data": {"id": pid, "alertas": []}}


app.include_router(api)


# --- controles do simulador --------------------------------------------------------


class CaosIn(BaseModel):
    taxa_429: float = Field(0, ge=0, le=1)
    taxa_500: float = Field(0, ge=0, le=1)
    latencia_ms: int = Field(0, ge=0, le=30000)
    proximas: list[int] = []
    duplicar_webhooks: int = Field(1, ge=1, le=100)
    embaralhar_webhooks: bool = False


@app.get("/_caos")
def ver_caos(est: EstadoDep):
    return est.caos.como_dict()


@app.post("/_caos")
def ligar_caos(est: EstadoDep, dados: CaosIn, _: AdminMock):
    if dados.taxa_429 + dados.taxa_500 > 1:
        return JSONResponse({"detail": "taxa_429 + taxa_500 não pode passar de 1"}, 422)
    with est.trava:
        est.caos.taxa_429 = dados.taxa_429
        est.caos.taxa_500 = dados.taxa_500
        est.caos.latencia_ms = dados.latencia_ms
        est.caos.proximas.clear()
        est.caos.proximas.extend(dados.proximas)
        est.caos.duplicar_webhooks = dados.duplicar_webhooks
        est.caos.embaralhar_webhooks = dados.embaralhar_webhooks
        return est.caos.como_dict()


@app.delete("/_caos")
def desligar_caos(est: EstadoDep, _: AdminMock):
    with est.trava:
        est.caos = type(est.caos)()
        return est.caos.como_dict()


@app.get("/_webhooks")
def ver_webhooks(request: Request, _: AdminMock):
    emissor = request.app.state.emissor
    if emissor is None:
        return {"ativo": False, "motivo": "MOCK_BLING_WEBHOOK_URL não configurada"}
    return {
        "ativo": True,
        "url": emissor.url,
        "desativados": sorted(emissor.desativados),
        "aguardando_nova_tentativa": len(emissor.reentregas),
        "pendentes": emissor.pendentes(),
        "ultimas_entregas": list(emissor.registro)[-30:],
    }


@app.post("/_webhooks/reativar")
def reativar_webhooks(request: Request, _: AdminMock):
    """Como no painel do Bling: depois de desativado, só volta reativando à mão."""
    emissor = request.app.state.emissor
    if emissor is not None:
        emissor.desativados.clear()
    return {"desativados": []}


class SaldoSilenciosoIn(BaseModel):
    codigo: str
    saldo: Decimal = Field(ge=0)


@app.post("/_estoque_sem_aviso")
def estoque_sem_aviso(est: EstadoDep, dados: SaldoSilenciosoIn, _: AdminMock):
    """Muda o saldo sem mandar webhook: a reconciliação diária é que tem de perceber."""
    with est.trava:
        if not est.definir_saldo_sem_aviso(dados.codigo, dados.saldo):
            return JSONResponse({"detail": f"produto {dados.codigo} não existe"}, 404)
    return {"codigo": dados.codigo, "saldo": str(dados.saldo), "aviso": "nenhum"}


class EntradaIn(BaseModel):
    codigo: str
    quantidade: Decimal = Field(gt=0, le=1000)


@app.post("/_demo/entrada-sem-aviso")
def entrada_sem_aviso(est: EstadoDep, dados: EntradaIn, _: AdminMock):
    """Mercadoria que entrou no Bling sem aviso: a reconciliação é que tem de perceber."""
    with est.trava:
        if not est.entrada_sem_aviso(dados.codigo, dados.quantidade):
            return JSONResponse({"detail": f"produto {dados.codigo} não existe"}, 404)
    return {"codigo": dados.codigo, "entrada": str(dados.quantidade)}


class AvisoRepetidoIn(BaseModel):
    codigo: str = "TESTE-CANECA"
    vezes: int = Field(50, ge=2, le=100)


@app.post("/_demo/aviso-repetido")
def aviso_repetido(est: EstadoDep, dados: AvisoRepetidoIn, _: AdminMock):
    """O mesmo aviso (mesmo eventId) entregue N vezes: o hub tem de gravar um só."""
    with est.trava:
        if not est.aviso_de_estoque_repetido(dados.codigo, dados.vezes):
            return JSONResponse({"detail": f"produto {dados.codigo} não existe"}, 404)
    return {"codigo": dados.codigo, "vezes": dados.vezes}


@app.post("/_reset")
def reset(request: Request, _: AdminMock):
    request.app.state.estado = Estado(pedido_baixa_estoque=PEDIDO_BAIXA_ESTOQUE)
    return {"status": "dados iniciais restaurados"}
