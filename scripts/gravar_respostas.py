"""Grava respostas reais da API v3 do Bling, anonimizadas, na pasta gravacoes/.

A pasta gravacoes/ é ignorada pelo Git: o resultado não "suja" o repositório nem trava o
git pull. Quem decide o que vira fixture (tests/fixtures/bling) copia de lá, depois de revisar.

Uso (com o Bling já conectado em /bling/login):
    python -m scripts.gravar_respostas

Faz cerca de 10 requisições, respeitando o limite de 3 por segundo.
NÃO provoca erro 429 de propósito: o Bling pode bloquear o IP.
Revise os arquivos gerados antes de subir para o GitHub.
"""

import json
import sys
from pathlib import Path

import httpx2
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_engine
from app.erp import bling_oauth
from app.erp.base import ErpError, ErpRequestError
from app.erp.bling_client import BlingClient

DESTINO = Path(__file__).resolve().parent.parent / "gravacoes"
OCULTO = "<anonimizado>"

# Campos que podem identificar pessoas ou empresas. Dentro deles, todo texto é trocado.
SENSIVEIS = {
    "nome", "fantasia", "email", "emailNotaFiscal", "telefone", "celular", "fone",
    "numeroDocumento", "cpf", "cnpj", "ie", "rg", "inscricaoEstadual", "endereco",
    "enderecoGeral", "enderecoEntrega", "etiqueta", "cep", "bairro", "municipio",
    "complemento", "descricaoCurta", "descricaoComplementar", "observacoes",
    "observacoesInternas", "imagemURL", "link", "url", "codigoRastreamento",
}  # fmt: skip


def anonimizar(valor, sensivel: bool = False):
    if isinstance(valor, dict):
        return {k: anonimizar(v, sensivel or k in SENSIVEIS) for k, v in valor.items()}
    if isinstance(valor, list):
        return [anonimizar(v, sensivel) for v in valor]
    if sensivel and isinstance(valor, str) and valor:
        return OCULTO
    return valor


def salvar(nome: str, dados) -> None:
    arquivo = DESTINO / nome
    arquivo.write_text(
        json.dumps(anonimizar(dados), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"  gravado: gravacoes/{arquivo.name}")


def gravar(cliente: BlingClient, nome: str, caminho: str, params=None):
    try:
        dados = cliente.get_bruto(caminho, params)
    except ErpRequestError as exc:
        dados = exc.body
    salvar(nome, dados)
    return dados


def conferir_filtro_numero_loja(cliente: BlingClient, numero: str) -> None:
    """O hub evita pedido duplicado procurando pelo número da loja. Isto confere, na conta
    real, se o resumo traz o campo numeroLoja e se o filtro numerosLojas[] funciona."""
    dados = gravar(
        cliente,
        "pedidos_vendas_por_numero_loja.json",
        "/pedidos/vendas",
        [("numerosLojas[]", numero)],
    )
    itens = dados.get("data", []) if isinstance(dados, dict) else []
    tem_campo = all("numeroLoja" in p for p in itens) and bool(itens)
    so_o_certo = bool(itens) and all(str(p.get("numeroLoja")) == numero for p in itens)
    print(f"  conferência ({numero}): {len(itens)} pedido(s) devolvido(s)")
    print(f"    resumo traz numeroLoja: {'SIM' if tem_campo else 'NÃO'}")
    print(f"    filtro numerosLojas[] funciona: {'SIM' if so_o_certo else 'NÃO'}")
    if not (tem_campo and so_o_certo):
        print("    ATENÇÃO: a proteção contra pedido duplicado precisa de ajuste no Bling real.")


def gravar_situacoes(cliente: BlingClient) -> None:
    """Situações dos pedidos de venda DESTA conta (6 em aberto, 9 atendido... e as criadas
    pelo usuário). O hub usa os ids para saber quais pedidos ainda reservam estoque."""
    modulos = gravar(cliente, "situacoes_modulos.json", "/situacoes/modulos")
    vendas = [
        m
        for m in (modulos.get("data", []) if isinstance(modulos, dict) else [])
        if "venda" in str(m.get("nome", "")).lower()
        or "venda" in str(m.get("descricao", "")).lower()
    ]
    if not vendas:
        print("  aviso: módulo de vendas não encontrado em /situacoes/modulos")
        return
    situacoes = gravar(cliente, "situacoes_vendas.json", f"/situacoes/modulos/{vendas[0]['id']}")
    for s in situacoes.get("data", []) if isinstance(situacoes, dict) else []:
        print(f"    situação {s.get('id')}: {s.get('nome')}")


def main() -> int:
    DESTINO.mkdir(parents=True, exist_ok=True)
    with Session(get_engine()) as session:
        cliente = BlingClient(
            lambda forcar: bling_oauth.token_valido(session, forcar_refresh=forcar)
        )
        try:
            produtos = gravar(cliente, "produtos.json", "/produtos", {"limite": 5})
            ids = [p["id"] for p in produtos.get("data", [])]
            if ids:
                gravar(cliente, "produto_detalhe.json", f"/produtos/{ids[0]}")
                gravar(
                    cliente,
                    "estoques_saldos.json",
                    "/estoques/saldos",
                    [("idsProdutos[]", str(i)) for i in ids],
                )
            else:
                print("  aviso: nenhum produto na conta. Cadastre 2 ou 3 no Bling e rode de novo.")
            gravar(cliente, "depositos.json", "/depositos")
            pedidos = gravar(cliente, "pedidos_vendas.json", "/pedidos/vendas", {"limite": 3})
            if pedidos.get("data"):
                primeiro = pedidos["data"][0]
                gravar(cliente, "pedido_venda_detalhe.json", f"/pedidos/vendas/{primeiro['id']}")
                conferir_filtro_numero_loja(cliente, primeiro.get("numeroLoja") or "LOJA-000001")
            else:
                print("  aviso: nenhum pedido na conta; faça uma compra na loja e rode de novo.")
            gravar(cliente, "contatos.json", "/contatos", {"limite": 2})
            gravar_situacoes(cliente)
            gravar(cliente, "erro_404.json", "/produtos/1")
        except ErpError as exc:
            print(f"ERRO: {exc}", file=sys.stderr)
            return 1

    # 401: token inventado, chamada direta (sem renovar).
    resp = httpx2.get(
        f"{get_settings().erp().api_url}/produtos",
        headers={"Authorization": "Bearer token-invalido", "enable-jwt": "1"},
        timeout=20,
    )
    salvar("erro_401.json", {"status": resp.status_code, "corpo": resp.json()})
    print("Pronto. Revise os arquivos antes de commitar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
