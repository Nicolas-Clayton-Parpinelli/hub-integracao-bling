"""Adaptador da API v3 real do Bling.

Não faz novas tentativas por conta própria: quem decide repetir é a fila de
tarefas (etapa 4). Aqui só traduzimos as respostas em exceções claras.
A única exceção é o 401: renova o token uma vez e repete a chamada.
"""

import threading
import time
from collections.abc import Callable
from decimal import Decimal

import httpx2

from app.config import get_settings
from app.erp.base import (
    Deposito,
    ErpAuthError,
    ErpClient,
    ErpRateLimited,
    ErpRequestError,
    ErpUnavailable,
    Produto,
    SaldoEstoque,
)


class LimitadorDeTaxa:
    """Garante no máximo N requisições por segundo neste processo.
    O Bling aceita 3 por segundo por conta; acima disso devolve 429.
    O padrão é 2,8 e não 3: a folga cobre a diferença entre o nosso relógio e o do Bling."""

    def __init__(self, por_segundo: float = 2.8, relogio=time.monotonic, dormir=time.sleep):
        self._intervalo = 1.0 / por_segundo
        self._proxima = 0.0
        self._trava = threading.Lock()
        self._relogio = relogio
        self._dormir = dormir

    def aguardar(self) -> None:
        with self._trava:
            agora = self._relogio()
            espera = self._proxima - agora
            if espera > 0:
                self._dormir(espera)
                agora += espera
            self._proxima = agora + self._intervalo


class BlingClient(ErpClient):
    def __init__(
        self,
        obter_token: Callable[[bool], str],
        transport: httpx2.BaseTransport | None = None,
        limitador: LimitadorDeTaxa | None = None,
    ):
        """obter_token(forcar_refresh) devolve um access token válido."""
        self._obter_token = obter_token
        self._limitador = limitador or LimitadorDeTaxa()
        self._http = httpx2.Client(
            base_url=get_settings().erp().api_url, transport=transport, timeout=20
        )

    def _get(self, caminho: str, params=None) -> dict:
        return self._requisitar("GET", caminho, params=params)

    def _requisitar(self, metodo: str, caminho: str, **kwargs) -> dict:
        for tentativa in (1, 2):
            self._limitador.aguardar()
            token = self._obter_token(tentativa == 2)
            try:
                resp = self._http.request(
                    metodo,
                    caminho,
                    headers={"Authorization": f"Bearer {token}", "enable-jwt": "1"},
                    **kwargs,
                )
            except httpx2.TransportError as exc:
                raise ErpUnavailable(f"Falha de rede em {metodo} {caminho}") from exc

            if resp.status_code == 401 and tentativa == 1:
                continue  # token pode ter sido revogado: renova e tenta uma vez
            return self._tratar(resp)
        raise AssertionError("inalcançável")

    @staticmethod
    def _tratar(resp: httpx2.Response) -> dict:
        s = resp.status_code
        if 200 <= s < 300:
            return resp.json() if resp.content else {}
        if s == 401:
            raise ErpAuthError("Bling recusou o token mesmo após renovar")
        if s == 429:
            raise ErpRateLimited("Bling: limite de requisições atingido (429)")
        if s >= 500:
            raise ErpUnavailable(f"Bling indisponível (HTTP {s})")
        try:
            corpo = resp.json()
        except ValueError:
            corpo = resp.text[:500]
        raise ErpRequestError(s, corpo)

    def get_bruto(self, caminho: str, params=None) -> dict:
        """JSON cru da API, sem conversão. Usado pelo gravador de respostas."""
        return self._get(caminho, params=params)

    # --- leitura -------------------------------------------------------------

    def listar_produtos(self, pagina: int = 1, limite: int = 100) -> list[Produto]:
        dados = self._get("/produtos", params={"pagina": pagina, "limite": limite})
        return [
            Produto(
                id=int(p["id"]),
                codigo=p.get("codigo") or "",
                nome=p.get("nome") or "",
                preco=Decimal(str(p.get("preco") or 0)),
            )
            for p in dados.get("data", [])
        ]

    def obter_saldos(self, produto_ids: list[int]) -> list[SaldoEstoque]:
        if not produto_ids:
            return []
        params = [("idsProdutos[]", str(i)) for i in produto_ids]
        dados = self._get("/estoques/saldos", params=params)
        return [
            SaldoEstoque(
                produto_id=int(s["produto"]["id"]),
                saldo_fisico=Decimal(str(s.get("saldoFisicoTotal") or 0)),
                saldo_virtual=Decimal(str(s.get("saldoVirtualTotal") or 0)),
            )
            for s in dados.get("data", [])
        ]

    def listar_depositos(self) -> list[Deposito]:
        dados = self._get("/depositos")
        return [
            Deposito(
                id=int(d["id"]),
                descricao=d.get("descricao") or "",
                padrao=bool(d.get("padrao")),
            )
            for d in dados.get("data", [])
        ]
