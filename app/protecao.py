"""Proteções de borda do serviço publicado (juiz de segurança, etapa 10).

- Tamanho máximo do corpo: um POST gigante não é lido inteiro antes da assinatura ser conferida.
- Limite de requisições por IP nas rotas públicas que gravam algo (checkout, login do painel,
  início do OAuth): sem isso, um script esvaziava o estoque da demo ou enchia tabelas.
- Cabeçalhos de segurança em todas as respostas.

Tudo em memória, por processo: serve para um serviço único (ADR 0008). Com várias instâncias,
o limite viraria por instância; aí o certo é o limitador na borda (proxy/CDN).
"""

import ipaddress
import threading
import time
from collections import defaultdict, deque

from app.config import get_settings

LIMITE_CORPO_BYTES = 256 * 1024

# (método, caminho) -> (requisições, janela em segundos). Caminho terminado em "/" vale como
# prefixo. As ações do painel entram aqui porque o visitante da demonstração pode clicá-las
# sem senha: sem limite, um script lotaria as threads e derrubaria a demo (juiz 4, rodada 2).
LIMITES = {
    ("POST", "/painel/demo/"): (6, 60),
    ("POST", "/painel/caos/"): (10, 60),
    ("POST", "/painel/reconciliacao/rodar"): (5, 60),
    ("POST", "/loja/checkout"): (10, 60),
    ("POST", "/checkout"): (10, 60),  # loja sem prefixo (compose)
    ("POST", "/painel/entrar"): (10, 60),
    ("POST", "/painel/entrar-visitante"): (10, 60),
    ("GET", "/bling/login"): (10, 60),
}


def _cabecalho(scope, nome: bytes) -> str | None:
    for chave, valor in scope.get("headers", []):
        if chave == nome:
            return valor.decode("latin-1").strip()
    return None


def _publico(texto: str) -> bool:
    try:
        ip = ipaddress.ip_address(texto)
    except ValueError:
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved)


def ip_do_cliente(scope) -> str:
    """IP de quem chamou, para o limite de requisições.

    Sem proxy na frente (CONFIAR_X_FORWARDED_FOR=false), vale só o IP da conexão: qualquer
    cabeçalho seria forjável. Atrás do Render, que fica atrás da Cloudflare:
    1. `True-Client-IP`, que a Cloudflare preenche e sobrescreve (o cliente não forja);
    2. se faltar, o `X-Forwarded-For` lido da direita para a esquerda. O Render só ACRESCENTA
       ao cabeçalho, então o primeiro item é o que o cliente quiser; o último IP público é o
       que um proxy nosso viu.
    """
    if get_settings().confiar_x_forwarded_for:
        real = _cabecalho(scope, b"true-client-ip")
        if real and _publico(real):
            return real
        cadeia = _cabecalho(scope, b"x-forwarded-for")
        if cadeia:
            for item in reversed([i.strip() for i in cadeia.split(",")]):
                if _publico(item):
                    return item
    cliente = scope.get("client")
    return cliente[0] if cliente else "desconhecido"


class Limitador:
    def __init__(self) -> None:
        self._trava = threading.Lock()
        self._vistos: dict[tuple, deque] = defaultdict(deque)

    def permitir(
        self, chave: tuple, maximo: int, janela_s: float, agora: float | None = None
    ) -> bool:
        agora = time.monotonic() if agora is None else agora
        with self._trava:
            fila = self._vistos[chave]
            while fila and fila[0] <= agora - janela_s:
                fila.popleft()
            if len(fila) >= maximo:
                return False
            fila.append(agora)
            if len(self._vistos) > 10_000:  # teto de memória: esquece os mais antigos
                for velha in list(self._vistos)[:5_000]:
                    self._vistos.pop(velha, None)
            return True


LIMITADOR = Limitador()

CABECALHOS = [
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
    # O painel e a loja usam CSS embutido no HTML e nenhum JavaScript.
    (
        b"content-security-policy",
        b"default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        b"script-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'self'",
    ),
]
CABECALHOS_DOCS = [  # /docs do FastAPI carrega o Swagger de um CDN
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"same-origin"),
]


async def _responder(send, status: int, texto: str) -> None:
    corpo = texto.encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"retry-after", b"60")],
        }
    )
    await send({"type": "http.response.body", "body": corpo})


class Protecao:
    """Middleware ASGI na frente de tudo (hub, loja montada e Bling falso montado)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("protecao_aplicada"):
            # No serviço único, o Starlette da frente já protegeu; o hub montado não repete.
            return await self.app(scope, receive, send)
        scope["protecao_aplicada"] = True
        caminho, metodo = scope["path"], scope["method"]

        for (m, prefixo), (maximo, janela) in LIMITES.items():
            casa = caminho.startswith(prefixo) if prefixo.endswith("/") else caminho == prefixo
            if metodo == m and casa:
                if not LIMITADOR.permitir((ip_do_cliente(scope), m, prefixo), maximo, janela):
                    return await _responder(send, 429, "Muitas tentativas. Espere um minuto.")
                break

        tamanho = 0
        for nome, valor in scope.get("headers", []):
            if nome == b"content-length" and valor.isdigit():
                tamanho = int(valor)
        if tamanho > LIMITE_CORPO_BYTES:
            return await _responder(send, 413, "Corpo grande demais.")

        lidos = 0

        async def receber():
            nonlocal lidos
            mensagem = await receive()
            if mensagem["type"] == "http.request":
                lidos += len(mensagem.get("body", b""))
                if lidos > LIMITE_CORPO_BYTES:  # corpo sem Content-Length (chunked)
                    raise CorpoGrandeDemais()
            return mensagem

        extras = CABECALHOS_DOCS if caminho.startswith(("/docs", "/redoc")) else CABECALHOS
        if get_settings().painel_cookie_seguro:  # só no ar, com HTTPS
            extras = [*extras, (b"strict-transport-security", b"max-age=31536000")]

        async def enviar(mensagem):
            if mensagem["type"] == "http.response.start":
                existentes = {n.lower() for n, _ in mensagem.get("headers", [])}
                mensagem["headers"] = list(mensagem.get("headers", [])) + [
                    (n, v) for n, v in extras if n not in existentes
                ]
            await send(mensagem)

        try:
            await self.app(scope, receber, enviar)
        except CorpoGrandeDemais:
            await _responder(send, 413, "Corpo grande demais.")


class CorpoGrandeDemais(Exception):
    pass
