"""Peças compartilhadas pelos testes da fila e do webhook."""

import json
import threading
from decimal import Decimal

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db import get_engine
from app.erp.base import Produto, SaldoEstoque
from app.main import app
from app.pedidos.assinatura import assinar

client = TestClient(app)
SEGREDO = "segredo-webhook-teste"


class ErpFalso:
    """ERP em memória que registra cada chamada. 'falhas' é uma lista de exceções
    lançadas, em ordem, nas próximas chamadas a criar_pedido_venda."""

    def __init__(self):
        self.catalogo = {"TESTE-CANECA": 501, "TESTE-CAM-P": 502}
        self.falhas: list[Exception] = []
        self.buscas, self.contatos = [], []
        self.pedidos: dict[str, int] = {}  # numero_loja -> id
        self.criacoes = 0
        self.saldos: dict[int, Decimal] = {}
        self.leituras_de_saldo = 0
        self._trava = threading.Lock()

    def obter_saldos(self, produto_ids):
        self.leituras_de_saldo += 1
        return [
            SaldoEstoque(p, self.saldos[p], self.saldos[p]) for p in produto_ids if p in self.saldos
        ]

    def buscar_produto_por_codigo(self, codigo):
        self.buscas.append(codigo)
        pid = self.catalogo.get(codigo)
        return Produto(pid, codigo, codigo, Decimal(1)) if pid else None

    def criar_contato(self, cliente):
        self.contatos.append(cliente)
        return 900 + len(self.contatos)

    def obter_pedido_venda(self, pedido_id):
        for numero, pid in self.pedidos.items():
            if pid == pedido_id:
                return {"id": pid, "numeroLoja": numero, "situacao": {"id": 6, "valor": 0}}
        return None

    def buscar_pedido_por_numero_loja(self, numero_loja):
        return self.pedidos.get(numero_loja)

    def criar_pedido_venda(self, contato_id, itens, numero_loja, data):
        with self._trava:
            if self.falhas:
                raise self.falhas.pop(0)
            self.criacoes += 1
            self.pedidos[numero_loja] = 7000 + self.criacoes
            return self.pedidos[numero_loja]


def pedido_da_loja(id_externo="LOJA-000001"):
    return {
        "id_externo": id_externo,
        "cliente": {"nome": "Ana Souza", "email": "ana@exemplo.com", "documento": "12345678909"},
        "itens": [
            {
                "sku": "TESTE-CANECA",
                "descricao": "Caneca",
                "quantidade": 2,
                "preco_unitario": "34.50",
            },
            {
                "sku": "TESTE-CAM-P",
                "descricao": "Camiseta",
                "quantidade": 1,
                "preco_unitario": "49.90",
            },
        ],
    }


def enviar_webhook(dados, segredo=SEGREDO):
    corpo = json.dumps(dados).encode()
    return client.post(
        "/webhooks/loja/pedidos",
        content=corpo,
        headers={"Content-Type": "application/json", **assinar(segredo, corpo)},
    )


def vencer_esperas():
    """Pula a espera entre tentativas: todas as tarefas pendentes ficam vencidas agora."""
    with get_engine().begin() as c:
        c.execute(text("UPDATE tarefas SET proxima_execucao = now() WHERE status = 'pendente'"))


def eventos(pedido_id):
    return [e["tipo"] for e in client.get(f"/pedidos/{pedido_id}").json()["eventos"]]
