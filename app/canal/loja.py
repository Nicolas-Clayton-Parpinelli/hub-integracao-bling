"""Cliente do hub para a API da loja. Do mesmo jeito que o ErpClient isola o ERP,
este isola a loja: trocar por Nuvemshop ou Shopify seria outra implementação."""

import json
from datetime import datetime
from decimal import Decimal

import httpx2

from app import http_compartilhado
from app.config import get_settings
from app.metricas import Cronometro, normalizar_caminho
from app.pedidos.assinatura import assinar


class CanalError(Exception):
    """Erro ao falar com a loja."""


class CanalIndisponivel(CanalError):
    """Loja fora do ar ou com erro 5xx: vale tentar de novo."""


class ProdutoNaoExisteNaLoja(CanalError):
    """O SKU existe no ERP, mas não na loja: nada a atualizar."""


class LojaClient:
    def __init__(self, transport: httpx2.BaseTransport | None = None):
        s = get_settings()
        self._segredo = s.loja_webhook_secret
        if transport is None:
            self._http = http_compartilhado.cliente(s.loja_api_url, 15)
        else:
            self._http = httpx2.Client(base_url=s.loja_api_url, transport=transport, timeout=15)

    def _requisitar(
        self, metodo: str, rota: str, dados: dict | None = None, rotulo: str | None = None
    ):
        """rotulo: nome da rota nas métricas ('/api/produtos/{sku}'), para não virar uma linha
        por produto no painel."""
        corpo = json.dumps(dados).encode() if dados is not None else b""
        cab = assinar(self._segredo, corpo, contexto=f"hub->loja {metodo} {rota}", prefixo="X-Hub")
        if dados is not None:
            cab["Content-Type"] = "application/json"
        with Cronometro("loja", f"{metodo} {rotulo or normalizar_caminho(rota)}") as c:
            try:
                resp = self._http.request(metodo, rota, content=corpo, headers=cab)
            except httpx2.TransportError as exc:
                raise CanalIndisponivel(f"Loja fora do ar ({metodo} {rota})") from exc
            c.status = resp.status_code
        if resp.status_code == 404:
            raise ProdutoNaoExisteNaLoja(resp.json().get("detail", "não encontrado"))
        if resp.status_code >= 500:
            raise CanalIndisponivel(f"Loja respondeu {resp.status_code}")
        if resp.status_code >= 400:
            raise CanalError(f"Loja recusou ({resp.status_code}): {resp.text[:200]}")
        return resp.json()

    def listar_produtos(self) -> list[dict]:
        """Cada item: sku, nome, preco, estoque e pendentes_hub (vendas ainda não entregues)."""
        return self._requisitar("GET", "/api/produtos")

    def listar_skus(self) -> list[str]:
        return [p["sku"] for p in self.listar_produtos()]

    def obter_produto(self, sku: str) -> dict | None:
        try:
            return self._requisitar("GET", f"/api/produtos/{sku}", rotulo="/api/produtos/{sku}")
        except ProdutoNaoExisteNaLoja:
            return None

    def atualizar_produto(
        self,
        sku: str,
        disponivel_erp: int | None = None,
        preco: Decimal | None = None,
        calculado_em: datetime | None = None,
    ) -> dict:
        dados = {}
        if disponivel_erp is not None:
            dados["disponivel_erp"] = disponivel_erp
        if calculado_em is not None:
            dados["calculado_em"] = calculado_em.isoformat()
        if preco is not None:
            dados["preco"] = str(preco)
        return self._requisitar("PUT", f"/api/produtos/{sku}", dados, rotulo="/api/produtos/{sku}")


def criar_loja_client() -> LojaClient:
    return LojaClient()
