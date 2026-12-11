"""Reconciliação diária: compara a loja com o ERP, corrige o que é seguro e guarda o resto
para aprovação.

Regra (ADR 0006, mesma do ADR 0005: erro só pode vender de menos, nunca a mais):
- loja com MAIS estoque do que devia: corrige na hora (baixar nunca vende o que não tem);
- loja com MENOS estoque do que devia: espera aprovação (a diferença não foi explicada);
- preço diferente: espera aprovação (é dinheiro);
- SKU só de um lado: só informa.

A rodada não é uma tarefa longa: uma tarefa lista os SKUs e enfileira uma por SKU. Assim cada
uma cabe no lease, tem novas tentativas e, se falhar demais, vai para a fila de mortos.
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.canal.loja import LojaClient
from app.config import get_settings
from app.erp import bling_oauth
from app.erp.base import ErpClient
from app.estoque import sincronizacao
from app.estoque.chaves import (
    TAREFA_RECALCULAR_ESTOQUE,
    TAREFA_RECALCULAR_PRECO,
    chave_estoque_id,
    chave_estoque_sku,
    chave_preco_id,
)
from app.fila import fila
from app.models import Divergencia, EstoqueSincronizado, ProdutoErp, ReconciliacaoExecucao, Tarefa

TAREFA_RECONCILIAR = "reconciliar"
TAREFA_RECONCILIAR_SKU = "reconciliar_sku"
FUSO = ZoneInfo("America/Sao_Paulo")
CENTAVO = Decimal("0.01")


class DecisaoInvalida(Exception):
    """A divergência não existe ou já foi decidida."""


def hoje_no_brasil(agora: datetime | None = None) -> date:
    return (agora or datetime.now(FUSO)).astimezone(FUSO).date()


def chave_rodada(execucao_id: int) -> str:
    return f"reconciliacao:{execucao_id}"


def chave_sku(execucao_id: int, sku: str) -> str:
    return f"reconciliacao:{execucao_id}:{sku}"


# --- criar rodadas ------------------------------------------------------------------


def iniciar_manual(session: Session, pedida_por: str) -> ReconciliacaoExecucao:
    execucao = ReconciliacaoExecucao(origem="manual", data=hoje_no_brasil(), pedida_por=pedida_por)
    session.add(execucao)
    session.flush()
    fila.enfileirar(session, TAREFA_RECONCILIAR, chave=chave_rodada(execucao.id))
    return execucao


def agendar_se_for_hora(session: Session, agora: datetime | None = None) -> int | None:
    """Cria a rodada agendada de hoje se já passou da hora e ela ainda não existe.

    No plano grátis do Render o serviço dorme: em vez de "às 3h em ponto", vale "na primeira
    chance depois das 3h". O índice único por dia impede rodada dupla entre reinícios e workers.
    """
    hora = get_settings().reconciliacao_hora
    if hora < 0:
        return None
    agora_br = (agora or datetime.now(FUSO)).astimezone(FUSO)
    if agora_br.hour < hora:
        return None
    novo_id = session.scalar(
        insert(ReconciliacaoExecucao)
        .values(origem="agendada", data=agora_br.date(), pedida_por="agendamento")
        .on_conflict_do_nothing(
            index_elements=["data"], index_where=ReconciliacaoExecucao.origem == "agendada"
        )
        .returning(ReconciliacaoExecucao.id)
    )
    if novo_id is not None:
        fila.enfileirar(session, TAREFA_RECONCILIAR, chave=chave_rodada(novo_id))
    return novo_id


# --- a rodada: lista e espalha --------------------------------------------------------


def _skus_do_erp(erp: ErpClient) -> set[str]:
    skus, pagina, limite = set(), 1, 100
    while True:
        produtos = erp.listar_produtos(pagina=pagina, limite=limite)
        skus.update(p.codigo for p in produtos if p.codigo)
        if len(produtos) < limite:
            return skus
        pagina += 1


def espalhar_rodada(session: Session, erp: ErpClient, loja: LojaClient, execucao_id: int) -> int:
    skus = {p["sku"] for p in loja.listar_produtos()} | _skus_do_erp(erp)
    execucao = session.get(ReconciliacaoExecucao, execucao_id)
    execucao.skus = len(skus)
    for sku in sorted(skus):
        fila.enfileirar(session, TAREFA_RECONCILIAR_SKU, chave=chave_sku(execucao_id, sku))
    return len(skus)


# --- um SKU -----------------------------------------------------------------------------


@dataclass
class _Achado:
    campo: str
    acao: str
    valor_loja: str = ""
    valor_esperado: str = ""
    origem_provavel: str = ""
    detalhe: str = ""


def _registrar(session: Session, execucao_id: int, sku: str, achado: _Achado) -> None:
    # Retentativa da mesma tarefa não duplica: um registro por (rodada, sku, campo).
    session.execute(
        insert(Divergencia)
        .values(execucao_id=execucao_id, sku=sku, **achado.__dict__)
        .on_conflict_do_nothing(index_elements=["execucao_id", "sku", "campo"])
    )


def _resolver_antigas(session: Session, sku: str, campo: str, detalhe: str) -> None:
    session.execute(
        update(Divergencia)
        .where(Divergencia.sku == sku, Divergencia.campo == campo, Divergencia.acao == "pendente")
        .values(
            acao="resolvido",
            decidido_por="reconciliação",
            decidido_em=func.now(),
            detalhe=Divergencia.detalhe + " | " + detalhe,
        )
    )


def _recalculo_na_fila(session: Session, tipo: str, chaves: list[str]) -> bool:
    return (
        session.scalar(
            select(func.count())
            .select_from(Tarefa)
            .where(
                Tarefa.tipo == tipo,
                Tarefa.chave.in_(chaves),
                Tarefa.status.in_(("pendente", "executando")),
            )
        )
        > 0
    )


def _origem_provavel(session: Session, sku: str, saldo: Decimal, loja_estoque: int, pend: int):
    registro = session.get(EstoqueSincronizado, sku)
    if registro is None or registro.saldo_erp is None:
        return "sem_historico"
    if registro.saldo_erp != saldo:
        return "erp_mudou_sem_aviso"
    if registro.disponivel is not None and loja_estoque != max(0, registro.disponivel - pend):
        return "loja_alterada_por_fora"
    return "desconhecida"


def _numero(valor) -> str:
    """20.0 -> "20"; 2.50 -> "2.5" (o saldo do ERP vem decimal, a loja conta inteiros)."""
    return format(Decimal(str(valor)).normalize(), "f")


def _conferir_estoque(session, erp, loja, sku, erp_id, produto_loja) -> _Achado | None:
    if _recalculo_na_fila(
        session, TAREFA_RECALCULAR_ESTOQUE, [chave_estoque_sku(sku), chave_estoque_id(erp_id)]
    ):
        # Uma mudança explicada já está a caminho: comparar agora daria falso alarme.
        return _Achado("estoque", "em_andamento", detalhe="havia recálculo na fila; nada decidido")
    calculado_em = session.scalar(select(func.now()))
    reservas = sincronizacao.reservas_do_sku(session, erp, sku)  # antes do saldo: erra para menos
    saldos = erp.obter_saldos([erp_id])
    saldo = saldos[0].saldo_virtual if saldos else Decimal(0)
    esperado_hub = max(0, int(saldo - reservas))
    pend = int(produto_loja.get("pendentes_hub", 0))
    esperado_loja = max(0, esperado_hub - pend)
    na_loja = int(produto_loja["estoque"])
    conta = f"ERP {_numero(saldo)} − reservas {reservas} − vendas ainda não entregues {pend}"
    if na_loja == esperado_loja:
        _resolver_antigas(session, sku, "estoque", f"bateu na rodada: {conta} = {esperado_loja}")
        return None
    origem = _origem_provavel(session, sku, saldo, na_loja, pend)
    base = dict(valor_loja=str(na_loja), valor_esperado=str(esperado_loja), origem_provavel=origem)
    if na_loja > esperado_loja:
        resposta = loja.atualizar_produto(
            sku, disponivel_erp=esperado_hub, calculado_em=calculado_em
        )
        detalhe = (
            f"{conta} = {esperado_loja}; loja tinha {na_loja}, baixada para {resposta['estoque']}"
        )
        sincronizacao._gravar(
            session,
            sku,
            erp_produto_id=erp_id,
            saldo_erp=saldo,
            reservas=reservas,
            disponivel=esperado_hub,
            situacao="sincronizado",
            detalhe=f"reconciliação: {detalhe}",
        )
        _resolver_antigas(session, sku, "estoque", "loja corrigida para baixo pela reconciliação")
        return _Achado("estoque", "corrigido", detalhe=detalhe, **base)
    detalhe = f"{conta} = {esperado_loja}; loja tem {na_loja}. Subir só com aprovação"
    return _Achado("estoque", "pendente", detalhe=detalhe, **base)


def _conferir_preco(session, erp, sku, erp_id, produto_loja) -> _Achado | None:
    if _recalculo_na_fila(session, TAREFA_RECALCULAR_PRECO, [chave_preco_id(erp_id)]):
        return _Achado("preco", "em_andamento", detalhe="havia recálculo na fila; nada decidido")
    produto = erp.obter_produto(erp_id)
    if produto is None:
        return None
    no_erp = produto.preco.quantize(CENTAVO)
    na_loja = Decimal(str(produto_loja["preco"])).quantize(CENTAVO)
    if no_erp == na_loja:
        _resolver_antigas(session, sku, "preco", f"bateu na rodada: {no_erp}")
        return None
    return _Achado(
        "preco",
        "pendente",
        valor_loja=str(na_loja),
        valor_esperado=str(no_erp),
        detalhe=f"ERP {no_erp}, loja {na_loja}. Preço muda só com aprovação",
    )


def reconciliar_sku(
    session: Session, erp: ErpClient, loja: LojaClient, execucao_id: int, sku: str
) -> list[_Achado]:
    produto_loja = loja.obter_produto(sku)
    erp_id = sincronizacao._id_no_erp(session, erp, sku)
    if produto_loja is None and erp_id is None:
        return []
    if produto_loja is None or erp_id is None:
        lado = "ERP" if produto_loja is None else "loja"
        achado = _Achado("cadastro", "informativo", detalhe=f"SKU existe só na {lado}")
        _registrar(session, execucao_id, sku, achado)
        return [achado]
    achados = [
        a
        for a in (
            _conferir_estoque(session, erp, loja, sku, erp_id, produto_loja),
            _conferir_preco(session, erp, sku, erp_id, produto_loja),
        )
        if a is not None
    ]
    for achado in achados:
        _registrar(session, execucao_id, sku, achado)
    return achados


# --- decisões ---------------------------------------------------------------------------


def _decidir(session: Session, divergencia_id: int, quem: str, acao: str) -> Divergencia:
    quem = quem.strip()
    if not quem:
        raise DecisaoInvalida("Informe quem está decidindo")
    alvo = session.get(Divergencia, divergencia_id)
    if alvo is None:
        raise DecisaoInvalida("Divergência não encontrada")
    # Condicional: clique duplo ou duas abas não decidem duas vezes. Vale para todas as
    # pendências do mesmo SKU e campo (rodadas de dias diferentes apontam o mesmo problema).
    ids = session.scalars(
        update(Divergencia)
        .where(
            Divergencia.sku == alvo.sku,
            Divergencia.campo == alvo.campo,
            Divergencia.acao == "pendente",
        )
        .values(acao=acao, decidido_por=quem, decidido_em=func.now())
        .returning(Divergencia.id)
    ).all()
    if divergencia_id not in ids:
        raise DecisaoInvalida(f"Divergência já decidida ({alvo.acao})")
    return alvo


def aprovar(session: Session, divergencia_id: int, quem: str) -> Divergencia:
    """Aprovar não aplica o valor guardado (pode estar velho): pede um recálculo agora."""
    alvo = _decidir(session, divergencia_id, quem, "aprovado")
    if alvo.campo == "estoque":
        fila.enfileirar(session, TAREFA_RECALCULAR_ESTOQUE, chave=chave_estoque_sku(alvo.sku))
    elif alvo.campo == "preco":
        cache = session.get(ProdutoErp, (bling_oauth.provider(), alvo.sku))
        if cache is None:
            raise DecisaoInvalida("SKU sem id do ERP conhecido; rode a reconciliação de novo")
        fila.enfileirar(session, TAREFA_RECALCULAR_PRECO, chave=chave_preco_id(cache.erp_id))
    return alvo


def rejeitar(session: Session, divergencia_id: int, quem: str) -> Divergencia:
    """A loja fica como está. Se a diferença continuar, a próxima rodada aponta de novo."""
    return _decidir(session, divergencia_id, quem, "rejeitado")


def resumo(session: Session, execucao: ReconciliacaoExecucao) -> dict:
    contagem = dict(
        session.execute(
            select(Divergencia.acao, func.count())
            .where(Divergencia.execucao_id == execucao.id)
            .group_by(Divergencia.acao)
        ).all()
    )
    abertas = session.scalar(
        select(func.count())
        .select_from(Tarefa)
        .where(
            or_(
                Tarefa.chave == chave_rodada(execucao.id),
                Tarefa.chave.like(f"{chave_rodada(execucao.id)}:%"),
            ),
            Tarefa.tipo.in_((TAREFA_RECONCILIAR, TAREFA_RECONCILIAR_SKU)),
            Tarefa.status.in_(("pendente", "executando", "pausada")),
        )
    )
    mortas = session.scalar(
        select(func.count())
        .select_from(Tarefa)
        .where(
            or_(
                Tarefa.chave == chave_rodada(execucao.id),
                Tarefa.chave.like(f"{chave_rodada(execucao.id)}:%"),
            ),
            Tarefa.tipo.in_((TAREFA_RECONCILIAR, TAREFA_RECONCILIAR_SKU)),
            Tarefa.status == "morta",
        )
    )
    situacao = "em_andamento" if abertas else ("incompleta" if mortas else "concluida")
    return {
        "id": execucao.id,
        "origem": execucao.origem,
        "data": execucao.data.isoformat(),
        "pedida_por": execucao.pedida_por,
        "criada_em": execucao.criada_em.isoformat(),
        "skus": execucao.skus,
        "situacao": situacao,
        "tarefas_abertas": abertas,
        "tarefas_mortas": mortas,
        "por_acao": contagem,
    }


def como_dict(d: Divergencia) -> dict:
    return {
        "id": d.id,
        "execucao_id": d.execucao_id,
        "sku": d.sku,
        "campo": d.campo,
        "valor_loja": d.valor_loja,
        "valor_esperado": d.valor_esperado,
        "origem_provavel": d.origem_provavel,
        "acao": d.acao,
        "detalhe": d.detalhe,
        "decidido_por": d.decidido_por,
        "decidido_em": d.decidido_em.isoformat() if d.decidido_em else None,
        "criada_em": d.criada_em.isoformat(),
    }
