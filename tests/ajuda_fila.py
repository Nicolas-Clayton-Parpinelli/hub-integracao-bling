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
        self.contatos_existentes = {}  # documento -> id de contato que já estava no ERP
        self.mudancas_de_situacao = []
        self.itens_enviados: dict = {}
        self.catalogo = {"TESTE-CANECA": 501, "TESTE-CAM-P": 502}
        self.falhas: list[Exception] = []
        self.buscas, self.contatos = [], []
        self.pedidos: dict[str, int] = {}  # numero_loja -> id
        self.criacoes = 0
        self.saldos: dict[int, Decimal] = {}
        self.precos: dict[str, Decimal] = {}
        self.situacoes: dict[int, int] = {}  # id do pedido no ERP -> situação (padrão 6)
        self.leituras_de_saldo = 0
        self._trava = threading.Lock()

    def listar_produtos(self, pagina=1, limite=100):
        todos = sorted(self.catalogo.items(), key=lambda kv: kv[1])
        fatia = todos[(pagina - 1) * limite : pagina * limite]
        return [Produto(pid, c, c, self.precos.get(c, Decimal(10))) for c, pid in fatia]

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

    def buscar_contato_por_documento(self, documento):
        for i, c in enumerate(self.contatos):
            if c.documento == documento:
                return 901 + i
        return self.contatos_existentes.get(documento)

    def mudar_situacao_pedido(self, pedido_id, situacao_id):
        with self._trava:
            if self.falhas:
                raise self.falhas.pop(0)
        self.situacoes[pedido_id] = situacao_id
        self.mudancas_de_situacao.append((pedido_id, situacao_id))

    def obter_produto(self, produto_id):
        for codigo, pid in self.catalogo.items():
            if pid == produto_id:
                return Produto(pid, codigo, codigo, self.precos.get(codigo, Decimal(10)))
        return None

    def obter_pedido_venda(self, pedido_id):
        for numero, pid in self.pedidos.items():
            if pid == pedido_id:
                situacao = self.situacoes.get(pid, 6)
                return {"id": pid, "numeroLoja": numero, "situacao": {"id": situacao, "valor": 0}}
        return None

    def buscar_pedido_por_numero_loja(self, numero_loja):
        return self.pedidos.get(numero_loja)

    def criar_pedido_venda(self, contato_id, itens, numero_loja, data):
        with self._trava:
            if self.falhas:
                raise self.falhas.pop(0)
            self.criacoes += 1
            self.pedidos[numero_loja] = 7000 + self.criacoes
            self.itens_enviados[numero_loja] = (contato_id, list(itens))  # o que foi cobrado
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
    resp = client.get(f"/pedidos/{pedido_id}", headers={"X-Admin-Token": "admin-teste"})
    return [e["tipo"] for e in resp.json()["eventos"]]


class LojaFalsa:
    """API da loja em memória: guarda o que o hub mandou. 'pendentes' imita as vendas que a
    loja ainda não entregou ao hub (a loja real desconta essas do disponível)."""

    def __init__(self, skus=("TESTE-CAM-P", "TESTE-CANECA", "TESTE-BONE")):
        self.skus = list(skus)
        self.estoque: dict[str, int] = {}
        self.precos: dict = {}
        self.pendentes: dict[str, int] = {}
        self.chamadas: list[tuple] = []

    def listar_skus(self):
        return list(self.skus)

    def obter_produto(self, sku):
        if sku not in self.skus:
            return None
        return {
            "sku": sku,
            "nome": sku,
            "preco": str(self.precos.get(sku, Decimal(10))),
            "estoque": self.estoque.get(sku, 0),
            "pendentes_hub": self.pendentes.get(sku, 0),
        }

    def listar_produtos(self):
        return [self.obter_produto(sku) for sku in self.skus]

    def atualizar_produto(self, sku, disponivel_erp=None, preco=None, calculado_em=None):
        from app.canal.loja import ProdutoNaoExisteNaLoja

        self.chamadas.append((sku, disponivel_erp, preco))
        if sku not in self.skus:
            raise ProdutoNaoExisteNaLoja(sku)
        if disponivel_erp is not None:
            self.estoque[sku] = max(0, disponivel_erp - self.pendentes.get(sku, 0))
        if preco is not None:
            self.precos[sku] = preco
        return {"sku": sku, "estoque": self.estoque.get(sku, 0), "preco": str(preco)}


def drenar():
    """Processa tudo o que está vencido na fila (envio, recálculos, avisos)."""
    from app.fila import worker

    while worker.processar_uma():
        pass


def tarefas_de(tipo):
    from sqlalchemy import func, select
    from sqlalchemy.orm import Session

    from app.models import Tarefa

    with Session(get_engine()) as s:
        return s.scalar(select(func.count()).select_from(Tarefa).where(Tarefa.tipo == tipo))


def descartar_recalculos():
    """Para testes da mecânica da fila de envio: tira do caminho os recálculos de estoque
    que cada compra também enfileira (eles têm testes próprios)."""
    with get_engine().begin() as c:
        c.execute(
            text(
                "UPDATE tarefas SET status = 'concluida'"
                " WHERE tipo LIKE 'recalcular_%' AND status = 'pendente'"
            )
        )
