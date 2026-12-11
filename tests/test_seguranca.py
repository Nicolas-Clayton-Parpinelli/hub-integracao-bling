"""Etapa 10, juiz de segurança: proteções de borda e autorização em todas as rotas."""

import time

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import protecao
from app.loja.main import app as loja_app
from app.main import app

cliente = TestClient(app, follow_redirects=False)

# Rotas do hub que respondem sem o X-Admin-Token, de propósito.
PUBLICAS = {
    ("GET", "/"),
    ("HEAD", "/"),
    ("GET", "/health"),
    ("GET", "/saude"),
    ("POST", "/webhooks/loja/pedidos"),  # assinado com HMAC
    ("POST", "/webhooks/loja/pedidos/cancelamentos"),  # assinado com HMAC (contexto próprio)
    ("POST", "/webhooks/{provider}"),  # assinado com HMAC
    ("GET", "/bling/login"),  # exige a sessão do painel (redireciona)
    ("GET", "/bling/callback"),  # exige o state amarrado ao cookie de quem começou
}


def _rotas(app_):
    """(métodos, caminho) de todas as rotas, inclusive as de routers incluídos. Nesta versão do
    FastAPI, include_router guarda um objeto que agrupa as rotas: sem descer nele, o teste via
    só 3 rotas e passava sem testar nada."""
    for rota in app_.routes:
        if isinstance(rota, APIRoute):
            yield rota.methods, rota.path
        elif hasattr(rota, "original_router"):
            prefixo = getattr(getattr(rota, "include_context", None), "prefix", "")
            for interna in rota.original_router.routes:
                if isinstance(interna, APIRoute):
                    yield interna.methods, prefixo + interna.path


def test_toda_rota_do_hub_exige_token_menos_as_publicas_de_proposito(session):
    conferidas = 0
    for metodos, caminho_modelo in _rotas(app):
        if caminho_modelo.startswith("/painel"):
            continue  # o painel tem a própria sessão e é testado em test_painel.py
        for metodo in metodos:
            if (metodo, caminho_modelo) in PUBLICAS:
                continue
            caminho = caminho_modelo
            for marcador, valor in (
                ("{pedido_id}", "1"),
                ("{tarefa_id}", "1"),
                ("{execucao_id}", "1"),
                ("{divergencia_id}", "1"),
                ("{provider}", "bling"),
            ):
                caminho = caminho.replace(marcador, valor)
            r = cliente.request(metodo, caminho, json={"nome": "x"})
            assert r.status_code == 401, (metodo, caminho_modelo, r.status_code)
            conferidas += 1
    assert conferidas >= 15  # se cair muito, o teste parou de enxergar as rotas


def test_corpo_grande_demais_e_recusado_antes_de_ler():
    r = cliente.post("/webhooks/bling", content=b"x" * (protecao.LIMITE_CORPO_BYTES + 1))
    assert r.status_code == 413


def test_corpo_sem_tamanho_declarado_tambem_tem_teto():
    def pedacos():
        for _ in range(300):
            yield b"x" * 1024

    r = cliente.post("/webhooks/bling", content=pedacos())
    assert r.status_code == 413


def test_checkout_tem_limite_por_ip(session):
    loja = TestClient(loja_app, follow_redirects=False)
    codigos = [loja.post("/checkout", data={"nome": "Ana"}).status_code for _ in range(12)]
    assert codigos[:10].count(429) == 0 and codigos[-1] == 429


def test_ip_do_cabecalho_so_vale_atras_de_proxy(monkeypatch):
    from app.config import get_settings

    scope = {"headers": [(b"x-forwarded-for", b"1.2.3.4, 10.0.0.1")], "client": ("10.0.0.1", 1)}
    assert protecao.ip_do_cliente(scope) == "10.0.0.1"  # sem proxy: o cabeçalho é forjável
    monkeypatch.setattr(get_settings(), "confiar_x_forwarded_for", True)
    assert protecao.ip_do_cliente(scope) == "1.2.3.4"


def test_ip_forjado_no_inicio_do_x_forwarded_for_nao_engana(monkeypatch):
    """O Render só acrescenta ao X-Forwarded-For: o que o atacante mandou fica à esquerda.
    Trocando o valor a cada requisição, ele escaparia do limite (juiz de segurança, rodada 2)."""
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "confiar_x_forwarded_for", True)
    forjado = {"headers": [(b"x-forwarded-for", b"6.6.6.6, 177.10.20.30, 10.0.0.1")]}
    assert protecao.ip_do_cliente(forjado) == "177.10.20.30"
    cloudflare = {
        "headers": [
            (b"x-forwarded-for", b"6.6.6.6, 177.10.20.30, 10.0.0.1"),
            (b"true-client-ip", b"189.1.2.3"),
        ]
    }
    assert protecao.ip_do_cliente(cloudflare) == "189.1.2.3"
    lixo = {"headers": [(b"true-client-ip", b"nao-e-ip")], "client": ("10.0.0.1", 1)}
    assert protecao.ip_do_cliente(lixo) == "10.0.0.1"


def test_limite_nao_e_burlado_trocando_o_x_forwarded_for(session, monkeypatch):
    from app.config import get_settings
    from app.loja.main import app as loja_app

    monkeypatch.setattr(get_settings(), "confiar_x_forwarded_for", True)
    loja = TestClient(loja_app, follow_redirects=False)
    codigos = [
        loja.post(
            "/checkout",
            data={"nome": "Ana"},
            headers={"X-Forwarded-For": f"6.6.6.{n}, 177.10.20.30"},
        ).status_code
        for n in range(12)
    ]
    assert codigos[-1] == 429


def test_cabecalhos_de_seguranca_em_todas_as_respostas():
    r = cliente.get("/")
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_assinatura_com_caractere_nao_ascii_da_401_e_nao_500(session):
    r = cliente.post(
        "/webhooks/loja/pedidos",
        content=b"{}",
        # Timestamp atual: senão a assinatura é recusada antes de chegar à comparação.
        headers={"X-Loja-Timestamp": str(int(time.time())), "X-Loja-Assinatura": "é".encode()},
    )
    assert r.status_code == 401
    r = cliente.post(
        "/webhooks/bling", content=b"{}", headers={"X-Bling-Signature-256": "sha256=é".encode()}
    )
    assert r.status_code == 401


def test_pedido_da_loja_nao_abre_pelo_numero_sequencial(session):
    from sqlalchemy.orm import Session

    from app.db import get_engine
    from app.loja.servico import semear_catalogo

    with Session(get_engine()) as s:
        semear_catalogo(s)
        s.commit()
    loja = TestClient(loja_app, follow_redirects=False)
    r = loja.post("/checkout", data={"qtd_TESTE-CANECA": "1", "nome": "Ana"})
    codigo = r.headers["location"].rsplit("/", 1)[1]
    assert len(codigo) >= 16 and not codigo.isdigit()
    assert loja.get("/pedidos/1").status_code == 404
    assert loja.get(f"/pedidos/{codigo}").status_code == 200


def test_tela_de_entrar_nao_mostra_texto_da_url(session):
    r = cliente.get("/painel/entrar?aviso=Ligue+para+0800+e+passe+o+token")
    assert "0800" not in r.text
    assert "conectar a conta do Bling" in cliente.get("/painel/entrar?motivo=bling").text


def test_hub_sozinho_tambem_recusa_subir_inseguro(monkeypatch):
    """A conferência de produção rodava só no serviço único: publicado pelo Dockerfile
    (app.main), o hub subia com segredo fraco (juízes 2 e 4, rodada 2)."""
    import pytest

    from app.config import get_settings
    from app.main import app as hub

    monkeypatch.setattr(get_settings(), "ambiente", "producao")
    monkeypatch.setattr(get_settings(), "admin_token", "curto")
    with pytest.raises(RuntimeError, match="ADMIN_TOKEN"):
        with TestClient(hub):
            pass


def test_acoes_do_painel_tem_limite_de_requisicoes(session):
    """O visitante da demonstração age sem senha: cada clique custa trabalho no servidor."""
    from app.protecao import LIMITADOR, LIMITES, Protecao  # noqa: F401

    chamadas = []

    async def app_interno(scope, receive, send):
        chamadas.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    protegido = Protecao(app_interno)
    c = TestClient(protegido)
    codigos = [c.post("/painel/demo/aviso-repetido").status_code for _ in range(8)]
    assert codigos[:6] == [200] * 6 and codigos[-1] == 429
    assert c.post("/painel/caos/limite").status_code == 200  # outro limite, outra conta
