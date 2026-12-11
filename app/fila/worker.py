"""Worker da fila. Roda como processo separado:  python -m app.fila.worker

Um único worker por instalação: o limite de 3 req/s do Bling é por conta, e o
limitador do cliente é por processo. Mais workers exigiriam dividir a taxa (ADR 0002).
"""

import logging
import signal
import threading
import time

from sqlalchemy.orm import Session

from app import metricas, retencao
from app.canal.loja import CanalError, criar_loja_client
from app.config import conferir_producao, get_settings
from app.db import get_engine
from app.erp.factory import criar_erp_client
from app.estoque import sincronizacao
from app.estoque.chaves import TAREFA_RECALCULAR_ESTOQUE, TAREFA_RECALCULAR_PRECO
from app.fila import chaves, fila
from app.models import Pedido
from app.pedidos import servico
from app.reconciliacao import servico as reconciliacao
from app.webhooks import processamento, recebimento

log = logging.getLogger("worker")


def executar_enviar_pedido(r: fila.Reivindicada) -> None:
    """Duas sessões: uma para o pedido, outra para o cliente do ERP.
    A renovação do token faz commit na sessão do ERP sem mexer no pedido."""
    engine = get_engine()
    with Session(engine) as trabalho, Session(engine) as sessao_erp:
        pedido = trabalho.get(Pedido, r.pedido_id)
        if pedido is None:
            return
        servico.enviar_ao_erp(trabalho, pedido, criar_erp_client(sessao_erp), r.tentativa)
        trabalho.commit()


def executar_cancelar_no_erp(r: fila.Reivindicada) -> None:
    engine = get_engine()
    with Session(engine) as trabalho, Session(engine) as sessao_erp:
        pedido = trabalho.get(Pedido, r.pedido_id)
        if pedido is None:
            return
        servico.cancelar_no_erp(trabalho, pedido, criar_erp_client(sessao_erp))
        trabalho.commit()


def _executar_por_chave(acao):
    """Executor das tarefas de releitura de pedido: a chave diz o recurso ('pedido:7')."""

    def executar(r: fila.Reivindicada) -> None:
        recurso_id = chaves.ler_chave_pedido(r.chave)
        engine = get_engine()
        with Session(engine) as trabalho, Session(engine) as sessao_erp:
            acao(trabalho, criar_erp_client(sessao_erp), recurso_id)
            trabalho.commit()

    return executar


def executar_recalcular_estoque(r: fila.Reivindicada) -> None:
    """Chave 'estoque:sku:X' ou, se o aviso veio só com o id do ERP, 'estoque:id:N'."""
    engine = get_engine()
    with Session(engine) as trabalho, Session(engine) as sessao_erp:
        erp = criar_erp_client(sessao_erp)
        avisos = processamento.avisos_da_chave(trabalho, r.chave)
        alvo = chaves.ler_chave_estoque(r.chave)
        sku = alvo.sku or sincronizacao.sku_do_produto(trabalho, erp, alvo.erp_produto_id)
        if sku is None:
            processamento.concluir_avisos(trabalho, avisos, "ignorado", "Produto sem SKU no ERP")
        else:
            detalhe = sincronizacao.recalcular_estoque(trabalho, erp, criar_loja_client(), sku)
            processamento.concluir_avisos(trabalho, avisos, "processado", detalhe)
        trabalho.commit()


def executar_recalcular_preco(r: fila.Reivindicada) -> None:
    engine = get_engine()
    with Session(engine) as trabalho, Session(engine) as sessao_erp:
        avisos = processamento.avisos_da_chave(trabalho, r.chave)
        produto_id = chaves.ler_chave_preco(r.chave)
        detalhe = sincronizacao.recalcular_preco(
            trabalho, criar_erp_client(sessao_erp), criar_loja_client(), produto_id
        )
        processamento.concluir_avisos(trabalho, avisos, "processado", detalhe)
        trabalho.commit()


def executar_reconciliar(r: fila.Reivindicada) -> None:
    """Chave 'reconciliacao:N': lista os SKUs e enfileira uma tarefa por SKU."""
    execucao_id = chaves.ler_chave_rodada(r.chave)
    engine = get_engine()
    with Session(engine) as trabalho, Session(engine) as sessao_erp:
        reconciliacao.espalhar_rodada(
            trabalho, criar_erp_client(sessao_erp), criar_loja_client(), execucao_id
        )
        trabalho.commit()


def executar_reconciliar_sku(r: fila.Reivindicada) -> None:
    """Chave 'reconciliacao:N:SKU'."""
    execucao_id, sku = chaves.ler_chave_sku_da_rodada(r.chave)
    engine = get_engine()
    with Session(engine) as trabalho, Session(engine) as sessao_erp:
        reconciliacao.reconciliar_sku(
            trabalho, criar_erp_client(sessao_erp), criar_loja_client(), execucao_id, sku
        )
        trabalho.commit()


EXECUTORES = {
    servico.TAREFA_ENVIAR_PEDIDO: executar_enviar_pedido,
    recebimento.TAREFA_ATUALIZAR_PEDIDO: _executar_por_chave(processamento.atualizar_pedido),
    TAREFA_RECALCULAR_ESTOQUE: executar_recalcular_estoque,
    TAREFA_RECALCULAR_PRECO: executar_recalcular_preco,
    servico.TAREFA_CANCELAR_NO_ERP: executar_cancelar_no_erp,
    reconciliacao.TAREFA_RECONCILIAR: executar_reconciliar,
    reconciliacao.TAREFA_RECONCILIAR_SKU: executar_reconciliar_sku,
}

# Decisão da fila -> status do pedido ("pausada" é uma decisão: a tarefa volta como "pendente").
STATUS_DO_PEDIDO = {"pendente": "na_fila", "morta": "erro", "pausada": "aguardando_login"}


def _registrar_falha(r: fila.Reivindicada, exc: Exception) -> None:
    tipo = servico.classificar_erro(exc)
    with Session(get_engine()) as s:
        decisao = fila.falhar(s, r, str(exc), tipo)
        if decisao is None:
            log.warning("tarefa %s: resultado ignorado (lease venceu e outro worker pegou)", r.id)
            s.rollback()
            return
        pedido = s.get(Pedido, r.pedido_id) if r.pedido_id else None
        # "cancelado" também é final: se o envio falhar depois do cancelamento, a nova tentativa
        # tem de achar o pedido ainda cancelado (e não criá-lo no ERP).
        finais = ("enviado", "cancelado")
        if (
            pedido is not None
            and pedido.status not in finais
            and decisao.status in STATUS_DO_PEDIDO
        ):
            pedido.status = STATUS_DO_PEDIDO[decisao.status]
            pedido.ultimo_erro = str(exc)
            if decisao.status == "pendente":
                detalhe = (
                    f"tentativa {r.tentativa} falhou ({tipo}): {exc}. "
                    f"Nova tentativa em {decisao.espera_s:.0f}s"
                )
            elif decisao.status == "morta":
                detalhe = (
                    f"tentativa {r.tentativa} falhou ({tipo}): {exc}. Foi para a fila de mortos"
                )
            else:
                detalhe = f"{exc}. Aguardando novo login no Bling (sem gastar tentativa)"
            servico.registrar_evento(s, pedido, f"falha_{tipo}", detalhe)
        s.commit()
    log.info("tarefa %s tentativa %s: %s -> %s", r.id, r.tentativa, tipo, decisao.status)


def processar_uma() -> bool:
    """Recolhe leases vencidos, pega uma tarefa e executa. Devolve False se não havia nada."""
    with Session(get_engine()) as s:
        devolvidas = fila.recolher_leases_vencidos(s)
        if devolvidas:
            log.warning("leases vencidos devolvidos à fila: %s", devolvidas)
        r = fila.reivindicar(s)
    if r is None:
        return False

    try:
        EXECUTORES[r.tipo](r)
    except Exception as exc:  # qualquer falha vira decisão da fila, nunca derruba o worker
        if not isinstance(exc, servico.ErpError | CanalError):
            log.exception("erro inesperado na tarefa %s", r.id)
        _registrar_falha(r, exc)
        return True

    with Session(get_engine()) as s:
        if not fila.concluir(s, r):
            log.warning("tarefa %s concluída, mas o lease já tinha vencido", r.id)
        s.commit()
    return True


def tarefas_do_minuto() -> None:
    """Rotinas leves do worker, uma vez por minuto."""
    agendar_reconciliacao()
    with Session(get_engine()) as s:
        refeitas = processamento.varrer_agrupados(s)
        metricas.apagar_antigas(s)
        retencao.limpar(s)
        s.commit()
    if refeitas:
        log.info("%s aviso(s) agrupado(s) sem tarefa viva: releitura enfileirada de novo", refeitas)


def agendar_reconciliacao() -> None:
    """Cria a rodada do dia se já passou da hora (barato: uma inserção que quase sempre colide)."""
    with Session(get_engine()) as s:
        novo = reconciliacao.agendar_se_for_hora(s)
        s.commit()
    if novo is not None:
        log.info("reconciliação agendada do dia criada (rodada %s)", novo)


def rodar(parar: threading.Event) -> None:
    intervalo = get_settings().fila_intervalo_s
    log.info("worker iniciado (intervalo %.1fs)", intervalo)
    proxima_conferencia = 0.0
    descarga = metricas.descarregar_em_segundo_plano(parar)
    while not parar.is_set():
        if time.monotonic() >= proxima_conferencia:
            proxima_conferencia = time.monotonic() + 60
            try:
                tarefas_do_minuto()
            except Exception:
                log.exception("falha nas rotinas do minuto; tento de novo em 1 minuto")
        try:
            trabalhou = processar_uma()
        except Exception:
            log.exception("falha no laço do worker; tentando de novo")
            trabalhou = False
        if not trabalhou:
            parar.wait(intervalo)
    descarga.join(timeout=5)  # grava as últimas métricas antes de sair
    log.info("worker encerrado")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    conferir_producao()
    parar = threading.Event()
    # SIGTERM (docker stop) termina a tarefa atual e sai, sem largar nada pela metade.
    signal.signal(signal.SIGTERM, lambda *_: parar.set())
    signal.signal(signal.SIGINT, lambda *_: parar.set())
    rodar(parar)


if __name__ == "__main__":
    main()
