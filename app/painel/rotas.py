"""Painel de saúde: HTML feito no servidor (Jinja2), sem JavaScript de terceiros.

Toda página exige sessão (login com o ADMIN_TOKEN) e todo POST exige o token CSRF.
As páginas leem só o Postgres; as únicas chamadas para fora são as ações de botão
(caos do Bling falso)."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

import httpx2
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.config import get_settings
from app.db import get_session
from app.loja.models import LojaProduto
from app.models import (
    Divergencia,
    Pedido,
    ReconciliacaoExecucao,
    Tarefa,
    WebhookEvento,
)
from app.painel import dados, sessao
from app.reconciliacao import servico as reconciliacao
from app.routes.fila import reprocessar_tarefa

FUSO = ZoneInfo("America/Sao_Paulo")
router = APIRouter(prefix="/painel", include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
SessionDep = Annotated[Session, Depends(get_session)]
Logado = Annotated[sessao.Sessao, Depends(sessao.exigir_sessao)]
ComCsrf = Annotated[sessao.Sessao, Depends(sessao.exigir_csrf)]


def _hora(valor, formato="%d/%m %H:%M:%S"):
    if valor is None:
        return "—"
    if isinstance(valor, str):
        valor = datetime.fromisoformat(valor)
    return valor.astimezone(FUSO).strftime(formato)


def _brl(valor):
    texto = f"{Decimal(valor):,.2f}"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def _duracao(segundos):
    if segundos is None:
        return "—"
    segundos = int(segundos)
    if segundos < 90:
        return f"{segundos} s"
    if segundos < 5400:
        return f"{segundos // 60} min"
    if segundos < 172800:
        return f"{segundos // 3600} h"
    return f"{segundos // 86400} dias"


templates.env.filters["hora"] = _hora
templates.env.filters["brl"] = _brl
templates.env.filters["duracao"] = _duracao

MOTIVOS_PARA_ENTRAR = {"bling": "Entre no painel para conectar a conta do Bling."}

NOMES_NIVEL = {"ok": "Tudo certo", "atencao": "Atenção", "problema": "Problema"}
templates.env.globals["NOMES_NIVEL"] = NOMES_NIVEL


def _nome_publico(nome: str | None) -> str:
    """Para o visitante: 'Ana Souza' vira 'Ana S.'. Dado pessoal não aparece inteiro."""
    partes = (nome or "").split()
    if not partes:
        return "—"
    return partes[0] if len(partes) == 1 else f"{partes[0]} {partes[-1][0]}."


def _pagina(request: Request, nome: str, sessao_atual: sessao.Sessao | None, **contexto):
    visitante = sessao_atual is not None and not sessao_atual.admin
    contexto.update(
        csrf=sessao.csrf_de(sessao_atual.valor) if sessao_atual else "",
        visitante=visitante,
        pode_agir=bool(sessao_atual and sessao_atual.pode_agir()),
        nome_cliente=_nome_publico if visitante else (lambda n: n or "—"),
        visitante_liberado=get_settings().painel_visitante,
        modo=get_settings().erp_backend,
        demo=get_settings().demo_recomecar_ao_subir and get_settings().erp_backend == "mock",
        # Texto livre da URL só para quem está logado (as mensagens vêm das próprias ações).
        # Na tela pública de entrar, só códigos conhecidos: nada de texto escolhido por terceiros.
        aviso=(
            request.query_params.get("aviso", "")
            if sessao_atual
            else MOTIVOS_PARA_ENTRAR.get(request.query_params.get("motivo", ""), "")
        ),
    )
    return templates.TemplateResponse(request, nome, contexto)


def _voltar(destino: str, aviso: str = "") -> RedirectResponse:
    from urllib.parse import quote

    url = destino + (f"?aviso={quote(aviso)}" if aviso else "")
    return RedirectResponse(url, status_code=303)


# --- entrar e sair ----------------------------------------------------------------------


@router.get("/entrar", response_class=HTMLResponse)
def tela_entrar(request: Request):
    return _pagina(request, "entrar.html", None, erro="")


@router.post("/entrar")
def entrar(request: Request, token: Annotated[str, Form()] = ""):
    if not get_settings().admin_token:
        raise HTTPException(503, "ADMIN_TOKEN não configurado: o painel fica fechado")
    if not sessao.token_confere(token):
        resposta = _pagina(request, "entrar.html", None, erro="Token não confere.")
        resposta.status_code = 401
        return resposta
    resposta = RedirectResponse("/painel", status_code=303)
    sessao.gravar_cookie(resposta, sessao.nova_sessao())
    return resposta


@router.post("/entrar-visitante")
def entrar_como_visitante():
    """Para quem avalia o projeto sem o token: vê tudo, com nomes mascarados."""
    if not get_settings().painel_visitante or not get_settings().admin_token:
        raise HTTPException(404)
    resposta = RedirectResponse("/painel", status_code=303)
    sessao.gravar_cookie(resposta, sessao.nova_sessao(papel="visitante"))
    return resposta


@router.post("/sair")
def sair(_: ComCsrf):
    resposta = RedirectResponse("/painel/entrar", status_code=303)
    resposta.delete_cookie(sessao.COOKIE, path="/")
    return resposta


# --- páginas ----------------------------------------------------------------------------


@router.get("", response_class=HTMLResponse)
def visao_geral(request: Request, session: SessionDep, logado: Logado):
    return _pagina(
        request, "visao.html", logado, v=dados.visao_geral(session), caos_atual=_caos_atual()
    )


@router.get("/pedidos", response_class=HTMLResponse)
def pedidos(request: Request, session: SessionDep, logado: Logado):
    linhas = session.scalars(select(Pedido).order_by(Pedido.id.desc()).limit(100))
    return _pagina(request, "pedidos.html", logado, pedidos=list(linhas))


@router.get("/pedidos/{pedido_id}", response_class=HTMLResponse)
def pedido(pedido_id: int, request: Request, session: SessionDep, logado: Logado):
    p = session.scalars(
        select(Pedido).where(Pedido.id == pedido_id).options(selectinload(Pedido.eventos))
    ).first()
    if p is None:
        raise HTTPException(404, "Pedido não encontrado")
    tarefas = session.scalars(select(Tarefa).where(Tarefa.pedido_id == p.id).order_by(Tarefa.id))
    return _pagina(request, "pedido.html", logado, p=p, tarefas=list(tarefas))


@router.get("/fila", response_class=HTMLResponse)
def fila_pagina(request: Request, session: SessionDep, logado: Logado):
    mortas = session.scalars(select(Tarefa).where(Tarefa.status == "morta").order_by(Tarefa.id))
    agora = datetime.now(UTC)
    esperando = session.scalars(
        select(Tarefa)
        .where(Tarefa.status.in_(("pendente", "executando")))
        .order_by(Tarefa.proxima_execucao)
        .limit(50)
    )
    return _pagina(
        request,
        "fila.html",
        logado,
        resumo=dados.fila(session, agora),
        mortas=list(mortas),
        ativas=list(esperando),
        agora=agora,
    )


@router.get("/avisos", response_class=HTMLResponse)
def avisos(request: Request, session: SessionDep, logado: Logado):
    eventos = session.scalars(select(WebhookEvento).order_by(WebhookEvento.id.desc()).limit(100))
    return _pagina(
        request, "avisos.html", logado, resumo=dados.avisos(session), eventos=list(eventos)
    )


@router.get("/reconciliacao", response_class=HTMLResponse)
def reconciliacao_pagina(request: Request, session: SessionDep, logado: Logado):
    rodadas = session.scalars(
        select(ReconciliacaoExecucao).order_by(ReconciliacaoExecucao.id.desc()).limit(10)
    )
    pendentes = session.scalars(
        select(Divergencia).where(Divergencia.acao == "pendente").order_by(Divergencia.id)
    )
    recentes = session.scalars(
        select(Divergencia)
        .where(Divergencia.acao != "pendente")
        .order_by(Divergencia.id.desc())
        .limit(30)
    )
    return _pagina(
        request,
        "reconciliacao.html",
        logado,
        rodadas=[reconciliacao.resumo(session, r) for r in rodadas],
        pendentes=list(pendentes),
        recentes=list(recentes),
    )


# --- ações ------------------------------------------------------------------------------


@router.post("/fila/{tarefa_id}/reprocessar")
def reprocessar(tarefa_id: int, session: SessionDep, quem: ComCsrf):
    sessao.exigir_quem_pode_agir(quem)
    try:
        reprocessar_tarefa(session, tarefa_id)
    except HTTPException as exc:
        return _voltar("/painel/fila", exc.detail)
    return _voltar("/painel/fila", f"Tarefa {tarefa_id} voltou para a fila")


@router.post("/reconciliacao/rodar")
def rodar_reconciliacao(session: SessionDep, quem: ComCsrf, nome: Annotated[str, Form()] = ""):
    sessao.exigir_quem_pode_agir(quem)
    if not nome.strip():
        return _voltar("/painel/reconciliacao", "Informe seu nome para rodar")
    execucao = reconciliacao.iniciar_manual(session, _assinatura(nome, quem))
    session.commit()
    return _voltar("/painel/reconciliacao", f"Rodada {execucao.id} na fila")


@router.post("/reconciliacao/{divergencia_id}/{decisao}")
def decidir(
    divergencia_id: int,
    decisao: str,
    session: SessionDep,
    quem: ComCsrf,
    nome: Annotated[str, Form()] = "",
):
    sessao.exigir_quem_pode_agir(quem)
    acao = {"aprovar": reconciliacao.aprovar, "rejeitar": reconciliacao.rejeitar}.get(decisao)
    if acao is None:
        raise HTTPException(404)
    try:
        alvo = acao(session, divergencia_id, _assinatura(nome, quem) if nome.strip() else "")
    except reconciliacao.DecisaoInvalida as exc:
        session.rollback()
        return _voltar("/painel/reconciliacao", str(exc))
    session.commit()
    verbo = "aprovada" if decisao == "aprovar" else "rejeitada"
    return _voltar("/painel/reconciliacao", f"Divergência de {alvo.sku} {verbo} por {nome}")


def _assinatura(nome: str, quem: sessao.Sessao) -> str:
    """O registro diz quem decidiu e com que acesso: '(visitante)' não se confunde com o dono."""
    nome = nome.strip()[:100]
    return nome if quem.admin else f"{nome} (visitante)"


# Botões do teste de caos: só existem com o Bling falso. Nunca mexem no Bling real.
CAOS = {
    "normal": {},
    "limite": {"taxa_429": 0.5},
    "fora": {"taxa_500": 0.6},
    "lento": {"latencia_ms": 2500},
    "misto": {"taxa_429": 0.3, "taxa_500": 0.1, "latencia_ms": 2000},
}


def _bling_falso(metodo: str, rota: str, json: dict | None = None, timeout: float = 5):
    """Botões de demonstração: só existem com o Bling falso. Nunca mexem no Bling real."""
    s = get_settings()
    if s.erp_backend != "mock":
        raise HTTPException(404, "Só existe com o Bling falso")
    resp = httpx2.request(
        metodo,
        f"{s.mock_bling_url_interna}{rota}",
        json=json,
        headers={"X-Admin-Token": s.mock_bling_admin_token},
        timeout=timeout,
    )
    resp.raise_for_status()
    return resp.json()


def _caos_atual() -> str | None:
    """Qual perfil de caos está ligado, para o botão não ser um tiro no escuro."""
    if get_settings().erp_backend != "mock":
        return None
    try:
        atual = _bling_falso("GET", "/_caos", timeout=1)
    except (httpx2.HTTPError, HTTPException):
        return "desconhecido"
    for nome, perfil in CAOS.items():
        if all(float(atual.get(k, 0)) == float(v) for k, v in perfil.items()) and all(
            float(atual.get(k, 0)) == 0
            for k in ("taxa_429", "taxa_500", "latencia_ms")
            if k not in perfil
        ):
            return nome
    return "personalizado"


@router.post("/caos/{perfil}")
def caos(perfil: str, quem: ComCsrf):
    sessao.exigir_quem_pode_agir(quem)
    if perfil not in CAOS:
        raise HTTPException(404, "Perfil de caos desconhecido")
    try:
        _bling_falso("POST", "/_caos", CAOS[perfil])
    except httpx2.HTTPError:
        return _voltar("/painel", "O Bling falso não respondeu")
    texto = "Bling falso de volta ao normal" if perfil == "normal" else f"Caos ligado: {perfil}"
    return _voltar("/painel", texto)


@router.post("/demo/aviso-repetido")
def demo_aviso_repetido(quem: ComCsrf):
    """Momento 2 do plano: o mesmo aviso 50 vezes vira um registro só."""
    sessao.exigir_quem_pode_agir(quem)
    try:
        _bling_falso("POST", "/_demo/aviso-repetido", {"codigo": "TESTE-CANECA", "vezes": 50})
    except httpx2.HTTPError:
        return _voltar("/painel", "O Bling falso não respondeu")
    return _voltar(
        "/painel/avisos",
        "O Bling falso mandou o mesmo aviso 50 vezes. "
        "Em alguns segundos: 1 único e 49 descartados.",
    )


@router.post("/demo/estoque-por-fora")
def demo_estoque_por_fora(session: SessionDep, quem: ComCsrf):
    """Momento 3 do plano: estoque mexido por fora nos dois lados, para a reconciliação achar."""
    sessao.exigir_quem_pode_agir(quem)
    try:
        _bling_falso(
            "POST", "/_demo/entrada-sem-aviso", {"codigo": "TESTE-CAM-P", "quantidade": "8"}
        )
    except httpx2.HTTPError:
        return _voltar("/painel", "O Bling falso não respondeu")
    session.execute(
        update(LojaProduto)
        .where(LojaProduto.sku == "TESTE-CANECA")
        .values(estoque=LojaProduto.estoque + 15)
    )
    session.commit()
    return _voltar(
        "/painel/reconciliacao",
        "Por fora: o Bling ganhou 8 camisetas sem aviso e a loja ganhou 15 canecas a mais. "
        "Rode a reconciliação: a caneca volta sozinha e a camiseta espera a sua aprovação.",
    )
