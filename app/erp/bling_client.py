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

from app import http_compartilhado
from app.config import get_settings
from app.erp.base import (
    Cliente,
    Deposito,
    ErpAuthError,
    ErpClient,
    ErpRateLimited,
    ErpRequestError,
    ErpUnavailable,
    ItemPedido,
    Produto,
    SaldoEstoque,
)
from app.metricas import Cronometro, normalizar_caminho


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


# Um limitador para o processo inteiro: o limite do Bling é por conta, e o worker cria um
# cliente novo a cada tarefa. Um limitador por cliente deixaria tarefas seguidas passarem
# de 3 req/s (foi o que o teste de ponta a ponta pegou).
LIMITADOR_DO_PROCESSO = LimitadorDeTaxa()


class BlingClient(ErpClient):
    def __init__(
        self,
        obter_token: Callable[[bool], str],
        transport: httpx2.BaseTransport | None = None,
        limitador: LimitadorDeTaxa | None = None,
    ):
        """obter_token(forcar_refresh) devolve um access token válido."""
        self._obter_token = obter_token
        self._limitador = limitador or LIMITADOR_DO_PROCESSO
        self._provider = get_settings().erp().provider
        s = get_settings()
        if transport is None:
            self._http = http_compartilhado.cliente(s.erp().api_url, s.erp_timeout_s)
        else:
            self._http = httpx2.Client(
                base_url=s.erp().api_url, transport=transport, timeout=s.erp_timeout_s
            )

    def _get(self, caminho: str, params=None) -> dict:
        return self._requisitar("GET", caminho, params=params)

    def _requisitar(self, metodo: str, caminho: str, **kwargs) -> dict:
        for tentativa in (1, 2):
            self._limitador.aguardar()
            token = self._obter_token(tentativa == 2)
            # O cronômetro mede só a chamada: a espera do limitador (acima) é do hub, não do ERP.
            with Cronometro(self._provider, f"{metodo} {normalizar_caminho(caminho)}") as c:
                try:
                    resp = self._http.request(
                        metodo,
                        caminho,
                        headers={"Authorization": f"Bearer {token}", "enable-jwt": "1"},
                        **kwargs,
                    )
                except httpx2.TransportError as exc:
                    raise ErpUnavailable(f"Falha de rede em {metodo} {caminho}") from exc
                c.status = resp.status_code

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

    def buscar_produto_por_codigo(self, codigo: str) -> Produto | None:
        """Percorre o catálogo procurando o SKU. O hub guarda o resultado em cache,
        então isto roda uma vez por SKU, não uma vez por pedido."""
        pagina = 1
        while True:
            produtos = self.listar_produtos(pagina=pagina, limite=100)
            for p in produtos:
                if p.codigo == codigo:
                    return p
            if len(produtos) < 100:
                return None
            pagina += 1

    # --- escrita -------------------------------------------------------------

    def criar_contato(self, cliente: Cliente) -> int:
        corpo = {"nome": cliente.nome, "tipo": "F", "situacao": "A"}
        if cliente.documento:
            corpo["numeroDocumento"] = cliente.documento
        if cliente.email:
            corpo["email"] = cliente.email
        return int(self._requisitar("POST", "/contatos", json=corpo)["data"]["id"])

    def obter_produto(self, produto_id: int) -> Produto | None:
        try:
            p = self._get(f"/produtos/{produto_id}").get("data") or {}
        except ErpRequestError as exc:
            if exc.status == 404:
                return None
            raise
        return Produto(
            id=int(p["id"]),
            codigo=p.get("codigo") or "",
            nome=p.get("nome") or "",
            preco=Decimal(str(p.get("preco") or 0)),
        )

    def obter_pedido_venda(self, pedido_id: int) -> dict | None:
        try:
            return self._get(f"/pedidos/vendas/{pedido_id}").get("data")
        except ErpRequestError as exc:
            if exc.status == 404:
                return None
            raise

    def buscar_contato_por_documento(self, documento: str) -> int | None:
        dados = self._get("/contatos", params=[("numeroDocumento", documento), ("limite", "100")])
        # Mesma cautela do pedido: confere o campo, caso a API ignore o filtro.
        for c in dados.get("data", []):
            if "".join(ch for ch in str(c.get("numeroDocumento", "")) if ch.isdigit()) == documento:
                return int(c["id"])
        return None

    def mudar_situacao_pedido(self, pedido_id: int, situacao_id: int) -> None:
        self._requisitar("PATCH", f"/pedidos/vendas/{pedido_id}/situacoes/{situacao_id}")

    def buscar_pedido_por_numero_loja(self, numero_loja: str) -> int | None:
        dados = self._get(
            "/pedidos/vendas", params=[("numerosLojas[]", numero_loja), ("limite", "100")]
        )
        # Confere o campo em vez de confiar no filtro: se a API ignorar o parâmetro e
        # devolver tudo, ainda assim só um pedido com o número certo conta.
        for p in dados.get("data", []):
            if str(p.get("numeroLoja", "")) == numero_loja:
                return int(p["id"])
        return None

    def criar_pedido_venda(
        self, contato_id: int, itens: list[ItemPedido], numero_loja: str, data: str
    ) -> int:
        corpo = {
            "contato": {"id": contato_id},
            "data": data,
            "numeroLoja": numero_loja,
            "itens": [
                {
                    "produto": {"id": i.produto_id},
                    "codigo": i.codigo,
                    "descricao": i.descricao,
                    "quantidade": float(i.quantidade),
                    "valor": float(i.valor),
                }
                for i in itens
            ],
        }
        return int(self._requisitar("POST", "/pedidos/vendas", json=corpo)["data"]["id"])
