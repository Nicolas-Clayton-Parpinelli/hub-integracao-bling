"""Estado em memória do Bling falso.

Fica tudo em memória de propósito: o simulador precisa ser rápido, descartável e
voltar ao estado inicial com um POST /_reset. Quem guarda dados de verdade é o hub.
"""

import itertools
import random
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal

# Situações padrão do Bling para pedidos de venda (6, 9 e 15 aparecem na documentação de
# integradores; 12 = Cancelado no simulador). Cada conta pode criar outras.
EM_ABERTO, ATENDIDO, CANCELADO, EM_ANDAMENTO = 6, 9, 12, 15
SITUACOES = {
    EM_ABERTO: "Em aberto",
    ATENDIDO: "Atendido",
    CANCELADO: "Cancelado",
    EM_ANDAMENTO: "Em andamento",
}

CODE_VALIDADE_S = 30  # igual ao Bling: o code precisa ser trocado em 30 segundos
REFRESH_VALIDADE_S = 30 * 24 * 3600


@dataclass
class Caos:
    """Falhas de propósito, para testar a recuperação do hub."""

    taxa_429: float = 0.0
    taxa_500: float = 0.0
    latencia_ms: int = 0
    # Fila de status forçados: cada requisição consome um. Útil para testes e demonstração.
    proximas: deque = field(default_factory=deque)
    # Webhooks: cada aviso é entregue N vezes ao mesmo tempo (o Bling real pode repetir).
    duplicar_webhooks: int = 1
    # Webhooks: entrega cada lote na ordem inversa (o Bling não garante a ordem).
    embaralhar_webhooks: bool = False

    def como_dict(self) -> dict:
        return {
            "taxa_429": self.taxa_429,
            "taxa_500": self.taxa_500,
            "latencia_ms": self.latencia_ms,
            "proximas": list(self.proximas),
            "duplicar_webhooks": self.duplicar_webhooks,
            "embaralhar_webhooks": self.embaralhar_webhooks,
        }


class Estado:
    def __init__(
        self,
        *,
        limite_por_segundo: int = 3,
        access_validade_s: int = 21600,
        semente=None,
        pedido_baixa_estoque: bool = False,
    ):
        # Como a conta real de teste: pedido "Em aberto" NÃO baixa estoque. A baixa acontece
        # quando o pedido passa para "Atendido" (transição com "Lançar estoque").
        self.pedido_baixa_estoque = pedido_baixa_estoque
        self.trava = threading.RLock()
        self.limite_por_segundo = limite_por_segundo
        self.access_validade_s = access_validade_s
        self.sorteio = random.Random(semente)
        self.relogio = time.monotonic
        self._ids = itertools.count(17000000001)
        self.caos = Caos()
        self.codes: dict[str, dict] = {}
        self.access: dict[str, float] = {}
        self.refresh: dict[str, float] = {}
        self.janelas: dict[str, deque] = {}
        self.produtos: dict[int, dict] = {}
        self.depositos: dict[int, dict] = {}
        self.saldos: dict[tuple[int, int], Decimal] = {}
        self.contatos: dict[int, dict] = {}
        self.pedidos: dict[int, dict] = {}
        self.movimentos: list[dict] = []
        self.company_id = "empresa-falsa-1"
        # Avisos a entregar por webhook (o Emissor consome). Os dados iniciais não geram aviso.
        self.saida: deque = deque()
        self._avisar = False
        self._semear()
        self._avisar = True

    def emitir(self, evento: str, dados: dict, copias: int | None = None) -> None:
        """Mesmo envelope do Bling real: eventId, date, version, event, companyId, data.
        copias: entrega este aviso N vezes (o mesmo eventId), como o Bling às vezes faz."""
        if self._avisar:
            envelope = {
                "eventId": str(uuid.uuid4()),
                "date": datetime.now(UTC).isoformat(timespec="seconds"),
                "version": "v1",
                "event": evento,
                "companyId": self.company_id,
                "data": dados,
            }
            if copias:
                envelope["_copias"] = copias
            self.saida.append(envelope)

    def entrada_sem_aviso(self, codigo: str, quantidade: Decimal) -> bool:
        pid = next((i for i, p in self.produtos.items() if p["codigo"] == codigo), None)
        if pid is None:
            return False
        return self.definir_saldo_sem_aviso(codigo, self.saldo_total(pid) + quantidade)

    def aviso_de_estoque_repetido(self, codigo: str, copias: int) -> bool:
        """Para a demonstração: um aviso de estoque (sem mudar nada) entregue N vezes."""
        pid = next((i for i, p in self.produtos.items() if p["codigo"] == codigo), None)
        if pid is None:
            return False
        total = float(self.saldo_total(pid))
        self.emitir(
            "stock.updated",
            {"produto": {"id": pid}, "saldoFisicoTotal": total, "saldoVirtualTotal": total},
            copias=copias,
        )
        return True

    def novo_id(self) -> int:
        return next(self._ids)

    # --- dados iniciais ---------------------------------------------------------

    def _semear(self) -> None:
        dep = self.novo_id()
        self.depositos[dep] = {
            "id": dep,
            "descricao": "Geral",
            "situacao": 1,
            "padrao": True,
            "desconsiderarSaldo": False,
        }
        # Os mesmos SKUs cadastrados na conta de teste do Bling real: a loja funciona com os dois.
        for codigo, nome, preco, qtd in [
            ("TESTE-CAM-P", "Camiseta Teste P", "49.90", 12),
            ("TESTE-CANECA", "Caneca Teste 300ml", "34.50", 25),
            ("TESTE-BONE", "Bone Teste Preto", "59.00", 0),
        ]:
            pid = self.criar_produto(
                {
                    "nome": nome,
                    "codigo": codigo,
                    "preco": float(preco),
                    "tipo": "P",
                    "situacao": "A",
                    "formato": "S",
                }
            )
            self.saldos[(pid, dep)] = Decimal(qtd)
        cid = self.novo_id()
        self.contatos[cid] = {
            "id": cid,
            "nome": "Cliente da loja virtual",
            "codigo": "",
            "situacao": "A",
            "numeroDocumento": "",
            "telefone": "",
            "celular": "",
            "tipoPessoa": "F",
        }

    def criar_contato(self, dados: dict) -> int:
        cid = self.novo_id()
        self.contatos[cid] = {
            "id": cid,
            "nome": dados["nome"],
            "codigo": "",
            "situacao": dados.get("situacao", "A"),
            "numeroDocumento": dados.get("numeroDocumento", ""),
            "telefone": "",
            "celular": "",
            "tipoPessoa": dados.get("tipo", "F"),
            "email": dados.get("email", ""),
        }
        return cid

    @property
    def deposito_padrao(self) -> int:
        return next(d["id"] for d in self.depositos.values() if d["padrao"])

    # --- OAuth2 -----------------------------------------------------------------

    def emitir_code(self) -> str:
        code = secrets.token_hex(20)
        self.codes[code] = {"expira": self.relogio() + CODE_VALIDADE_S}
        return code

    def consumir_code(self, code: str) -> bool:
        dados = self.codes.pop(code, None)  # pop: uso único
        return bool(dados) and dados["expira"] >= self.relogio()

    def emitir_tokens(self) -> dict:
        access, refresh = secrets.token_hex(20), secrets.token_hex(20)
        agora = self.relogio()
        self.access[access] = agora + self.access_validade_s
        self.refresh[refresh] = agora + REFRESH_VALIDADE_S
        return {
            "access_token": access,
            "expires_in": self.access_validade_s,
            "token_type": "Bearer",
            "scope": "98309 318257570",
            "refresh_token": refresh,
        }

    def trocar_refresh(self, refresh: str) -> dict | None:
        """Como no Bling, o refresh token é trocado a cada uso: o antigo deixa de valer."""
        expira = self.refresh.pop(refresh, None)
        if expira is None or expira < self.relogio():
            return None
        return self.emitir_tokens()

    def token_valido(self, access: str) -> bool:
        expira = self.access.get(access)
        return expira is not None and expira >= self.relogio()

    def dentro_do_limite(self, access: str) -> bool:
        """Janela deslizante de 1 segundo por token."""
        agora = self.relogio()
        janela = self.janelas.setdefault(access, deque())
        while janela and agora - janela[0] >= 1.0:
            janela.popleft()
        if len(janela) >= self.limite_por_segundo:
            return False
        janela.append(agora)
        return True

    # --- caos -------------------------------------------------------------------

    def sortear_falha(self) -> int | None:
        if self.caos.proximas:
            status = self.caos.proximas.popleft()
            return None if status == 200 else status
        r = self.sorteio.random()
        if r < self.caos.taxa_429:
            return 429
        if r < self.caos.taxa_429 + self.caos.taxa_500:
            return 500
        return None

    # --- negócio ----------------------------------------------------------------

    def criar_produto(self, dados: dict) -> int:
        pid = self.novo_id()
        self.produtos[pid] = {
            "id": pid,
            "nome": dados["nome"],
            "codigo": dados.get("codigo", ""),
            "preco": float(dados.get("preco", 0)),
            "precoCusto": float(dados.get("precoCusto", 0)),
            "tipo": dados.get("tipo", "P"),
            "situacao": dados.get("situacao", "A"),
            "formato": dados.get("formato", "S"),
            "descricaoCurta": dados.get("descricaoCurta", ""),
            "imagemURL": "",
        }
        self.emitir("product.created", {"id": pid})
        return pid

    def saldo_total(self, pid: int) -> Decimal:
        return sum((q for (p, _), q in self.saldos.items() if p == pid), Decimal(0))

    def produto_com_estoque(self, pid: int) -> dict:
        p = dict(self.produtos[pid])
        p["estoque"] = {"saldoVirtualTotal": float(self.saldo_total(pid))}
        return p

    def definir_saldo_sem_aviso(self, codigo: str, saldo: Decimal) -> bool:
        """Mudança "por fora" para a demonstração da reconciliação: como um lançamento no
        Bling real que não chega ao hub (no localhost, nenhum aviso chega). Não emite webhook."""
        pid = next((i for i, p in self.produtos.items() if p["codigo"] == codigo), None)
        if pid is None:
            return False
        deps = [d for (p, d) in self.saldos if p == pid] or [next(iter(self.depositos))]
        for d in deps:
            self.saldos[(pid, d)] = Decimal(0)
        self.saldos[(pid, deps[0])] = saldo
        return True

    def lancar_estoque(
        self, pid: int, dep: int, operacao: str, quantidade: Decimal, obs: str
    ) -> int:
        atual = self.saldos.get((pid, dep), Decimal(0))
        if operacao == "B":  # balanço: define o saldo
            novo = quantidade
        elif operacao == "E":
            novo = atual + quantidade
        else:  # "S"
            novo = atual - quantidade
        self.saldos[(pid, dep)] = novo
        self.emitir(
            "stock.updated",
            {
                "produto": {"id": pid},
                "deposito": {"id": dep, "saldoFisico": float(novo), "saldoVirtual": float(novo)},
                "saldoFisicoTotal": float(self.saldo_total(pid)),
                "saldoVirtualTotal": float(self.saldo_total(pid)),
            },
        )
        mid = self.novo_id()
        self.movimentos.append(
            {
                "id": mid,
                "produto": pid,
                "deposito": dep,
                "operacao": operacao,
                "quantidade": float(quantidade),
                "observacoes": obs,
            }
        )
        return mid

    def criar_pedido(self, dados: dict) -> int:
        pid = self.novo_id()
        itens = dados["itens"]
        total = sum(Decimal(str(i["valor"])) * Decimal(str(i["quantidade"])) for i in itens)
        contato = self.contatos[dados["contato"]["id"]]
        numero = len(self.pedidos) + 1
        self.pedidos[pid] = {
            "id": pid,
            "numero": numero,
            "numeroLoja": dados.get("numeroLoja", ""),
            "data": dados.get("data") or date.today().isoformat(),
            "dataSaida": dados.get("dataSaida") or date.today().isoformat(),
            "dataPrevista": dados.get("dataPrevista") or date.today().isoformat(),
            "totalProdutos": float(total),
            "total": float(total),
            "contato": {
                "id": contato["id"],
                "nome": contato["nome"],
                "tipoPessoa": contato["tipoPessoa"],
                "numeroDocumento": contato["numeroDocumento"],
            },
            "situacao": {"id": EM_ABERTO, "valor": 0},
            "loja": {"id": dados.get("loja", {}).get("id", 0), "unidadeNegocio": {"id": 0}},
            "itens": [
                {
                    "id": self.novo_id(),
                    "codigo": self.produtos[i["produto"]["id"]]["codigo"],
                    "quantidade": float(i["quantidade"]),
                    "valor": float(i["valor"]),
                    "produto": {"id": i["produto"]["id"]},
                }
                for i in itens
            ],
        }
        self.emitir(
            "order.created",
            {"id": pid, "numero": numero, "numeroLoja": dados.get("numeroLoja", "")},
        )
        self.pedidos[pid]["estoque_lancado"] = False
        if self.pedido_baixa_estoque:
            self._lancar_estoque_do_pedido(pid, "S")
        return pid

    def _lancar_estoque_do_pedido(self, pid: int, operacao: str) -> None:
        pedido = self.pedidos[pid]
        for item in pedido["itens"]:
            self.lancar_estoque(
                item["produto"]["id"],
                self.deposito_padrao,
                operacao,
                Decimal(str(item["quantidade"])),
                f"Pedido {pedido['numero']}",
            )
        pedido["estoque_lancado"] = operacao == "S"

    def mudar_situacao(self, pid: int, situacao_id: int) -> bool:
        """PATCH /pedidos/vendas/{id}/situacoes/{idSituacao}. Atendido lança (baixa) o estoque;
        Cancelado devolve se já tinha sido lançado."""
        pedido = self.pedidos.get(pid)
        if pedido is None or situacao_id not in SITUACOES:
            return False
        if situacao_id == ATENDIDO and not pedido["estoque_lancado"]:
            self._lancar_estoque_do_pedido(pid, "S")
        elif situacao_id == CANCELADO and pedido["estoque_lancado"]:
            self._lancar_estoque_do_pedido(pid, "E")
        pedido["situacao"] = {"id": situacao_id, "valor": 0}
        self.emitir(
            "order.updated",
            {"id": pid, "numero": pedido["numero"], "numeroLoja": pedido["numeroLoja"]},
        )
        return True

    def alterar_produto(self, pid: int, dados: dict) -> bool:
        """PUT /produtos/{id}: muda nome, preço etc. e avisa product.updated."""
        if pid not in self.produtos:
            return False
        for campo in ("nome", "codigo", "preco", "precoCusto", "situacao"):
            if campo in dados and dados[campo] is not None:
                self.produtos[pid][campo] = dados[campo]
        self.emitir("product.updated", {"id": pid})
        return True
