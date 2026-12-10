from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class ErpToken(Base):
    """Tokens OAuth2 de um ERP. Os valores ficam criptografados (Fernet)."""

    __tablename__ = "erp_tokens"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    access_token_enc: Mapped[str] = mapped_column(Text)
    refresh_token_enc: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class OAuthState(Base):
    """Valor 'state' do OAuth2: protege o callback contra CSRF. Vale uma vez só."""

    __tablename__ = "oauth_states"

    state: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Pedido(Base):
    """Pedido recebido de um canal de venda (a loja) e o seu estado no ERP."""

    __tablename__ = "pedidos"
    __table_args__ = (
        UniqueConstraint("origem", "id_externo", name="uq_pedido_origem_externo"),
        # Reservas por SKU: itens @> '[{"sku": ...}]' a cada recálculo e na reconciliação.
        Index(
            "ix_pedidos_itens_gin",
            "itens",
            postgresql_using="gin",
            postgresql_ops={"itens": "jsonb_path_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    origem: Mapped[str] = mapped_column(String(30))
    id_externo: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(20), default="recebido")
    cliente_nome: Mapped[str] = mapped_column(String(120))
    cliente_email: Mapped[str] = mapped_column(String(160), default="")
    cliente_documento: Mapped[str] = mapped_column(String(14), default="")
    itens: Mapped[list] = mapped_column(JSONB)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    erp_pedido_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    # Situação do pedido no ERP (6 em aberto, 9 atendido...), relida quando o estoque é
    # recalculado. Decide se o pedido ainda reserva estoque.
    erp_situacao_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ultimo_erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    eventos: Mapped[list["PedidoEvento"]] = relationship(
        back_populates="pedido", order_by="PedidoEvento.id", cascade="all, delete-orphan"
    )


class PedidoEvento(Base):
    """Linha do tempo do pedido: cada passo fica registrado (vai para o painel na etapa 8)."""

    __tablename__ = "pedido_eventos"

    id: Mapped[int] = mapped_column(primary_key=True)
    pedido_id: Mapped[int] = mapped_column(ForeignKey("pedidos.id", ondelete="CASCADE"), index=True)
    tipo: Mapped[str] = mapped_column(String(30))
    detalhe: Mapped[str] = mapped_column(Text, default="")
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    pedido: Mapped[Pedido] = relationship(back_populates="eventos")


class ProdutoErp(Base):
    """Cache SKU -> id do produto no ERP. Evita varrer o catálogo a cada pedido."""

    __tablename__ = "produtos_erp"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    codigo: Mapped[str] = mapped_column(String(60), primary_key=True)
    erp_id: Mapped[int] = mapped_column(BigInteger, index=True)  # aviso do ERP traz só o id
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ClienteErp(Base):
    """Cache cliente -> contato no ERP (chave: CPF ou, sem CPF, e-mail)."""

    __tablename__ = "clientes_erp"

    provider: Mapped[str] = mapped_column(String(30), primary_key=True)
    chave: Mapped[str] = mapped_column(String(160), primary_key=True)
    erp_contato_id: Mapped[int] = mapped_column(BigInteger)


class Tarefa(Base):
    """Uma unidade de trabalho da fila (ex.: enviar o pedido 12 ao ERP).

    Ciclo: pendente -> executando (com lease) -> concluida | pendente (nova tentativa) | morta.
    Só pode existir UMA tarefa ativa (pendente/executando) por tipo e pedido: índice único parcial.
    """

    __tablename__ = "tarefas"
    __table_args__ = (
        Index("ix_tarefas_fila", "status", "proxima_execucao"),
        Index("ix_tarefas_chave", "chave"),
        # Reler um recurso (ex.: estoque do produto 7): no máximo UMA tarefa esperando.
        # Só 'pendente': um aviso que chega enquanto a releitura roda precisa de outra tarefa,
        # senão a última mudança se perde.
        Index(
            "uq_tarefa_pendente_por_chave",
            "tipo",
            "chave",
            unique=True,
            postgresql_where=text("status = 'pendente' AND chave IS NOT NULL"),
        ),
        Index(
            "uq_tarefa_ativa_por_pedido",
            "tipo",
            "pedido_id",
            unique=True,
            postgresql_where=text("status IN ('pendente', 'executando')"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    tipo: Mapped[str] = mapped_column(String(40))
    pedido_id: Mapped[int | None] = mapped_column(
        ForeignKey("pedidos.id", ondelete="CASCADE"), nullable=True
    )
    chave: Mapped[str | None] = mapped_column(String(80), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pendente", server_default="pendente")
    tentativas: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # Só aumenta (a cada reivindicação). É o token de fencing: "tentativas" pode voltar
    # (pausa por login, reprocessamento) e por isso não serve para isso.
    execucao: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    proxima_execucao: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    lease_ate: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ultimo_erro: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class WebhookEvento(Base):
    """Aviso recebido de um ERP. A chave única garante que o mesmo aviso, entregue de novo
    (o Bling repete), vira um registro só; as repetições só somam em 'duplicatas'."""

    __tablename__ = "webhook_eventos"
    __table_args__ = (
        UniqueConstraint("provider", "company_id", "event_id", name="uq_webhook_evento"),
        Index("ix_webhook_eventos_chave_status", "chave", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    provider: Mapped[str] = mapped_column(String(30))
    company_id: Mapped[str] = mapped_column(String(64), default="")
    event_id: Mapped[str] = mapped_column(String(100))
    evento: Mapped[str] = mapped_column(String(60), default="")
    data_evento: Mapped[str] = mapped_column(String(40), default="")
    payload: Mapped[dict] = mapped_column(JSONB)
    # recebido -> enfileirado | agrupado -> processado; ou ignorado / invalido / erro
    status: Mapped[str] = mapped_column(String(20), default="recebido")
    chave: Mapped[str | None] = mapped_column(String(80), nullable=True)
    detalhe: Mapped[str] = mapped_column(Text, default="")
    duplicatas: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    recebido_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    ultima_duplicata_em: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class EstoqueSincronizado(Base):
    """Último cálculo de estoque de cada SKU: o que o ERP tinha, quanto estava reservado
    e quanto foi mandado à loja. Vai para o painel (etapa 8) e a reconciliação (etapa 7)."""

    __tablename__ = "estoque_sincronizado"

    sku: Mapped[str] = mapped_column(String(60), primary_key=True)
    erp_produto_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    saldo_erp: Mapped[Decimal | None] = mapped_column(Numeric(14, 3), nullable=True)
    reservas: Mapped[Decimal] = mapped_column(Numeric(14, 3), default=0)
    disponivel: Mapped[int | None] = mapped_column(Integer, nullable=True)
    situacao: Mapped[str] = mapped_column(String(30), default="sincronizado")
    detalhe: Mapped[str] = mapped_column(Text, default="")
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ReconciliacaoExecucao(Base):
    """Uma rodada de reconciliação: a agendada (uma por dia, no fuso do Brasil) ou uma manual."""

    __tablename__ = "reconciliacao_execucoes"
    __table_args__ = (
        # Reinício do worker ou dois workers não criam duas rodadas agendadas no mesmo dia.
        Index(
            "uq_reconciliacao_agendada_por_dia",
            "data",
            unique=True,
            postgresql_where=text("origem = 'agendada'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    origem: Mapped[str] = mapped_column(String(20))  # agendada | manual
    data: Mapped[date] = mapped_column(Date)
    pedida_por: Mapped[str] = mapped_column(String(120), default="")
    skus: Mapped[int | None] = mapped_column(Integer, nullable=True)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Divergencia(Base):
    """O que uma rodada encontrou de diferente entre a loja e o ERP, e o que foi feito.

    acao: corrigido (automático, só para baixar), pendente (espera aprovação), aprovado,
    rejeitado, resolvido (sumiu sozinha antes da decisão), em_andamento (havia recálculo na
    fila, nada foi decidido) ou informativo (cadastro só de um lado)."""

    __tablename__ = "divergencias"
    __table_args__ = (UniqueConstraint("execucao_id", "sku", "campo"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    execucao_id: Mapped[int] = mapped_column(
        ForeignKey("reconciliacao_execucoes.id", ondelete="CASCADE"), index=True
    )
    sku: Mapped[str] = mapped_column(String(60), index=True)
    campo: Mapped[str] = mapped_column(String(20))  # estoque | preco | cadastro
    valor_loja: Mapped[str] = mapped_column(String(40), default="")
    valor_esperado: Mapped[str] = mapped_column(String(40), default="")
    origem_provavel: Mapped[str] = mapped_column(String(40), default="")
    acao: Mapped[str] = mapped_column(String(20))
    detalhe: Mapped[str] = mapped_column(Text, default="")
    decidido_por: Mapped[str] = mapped_column(String(120), default="")
    decidido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class MetricaMinuto(Base):
    """Chamadas somadas por minuto, origem, endpoint e status (0 = sem resposta).

    As colunas ate_*ms contam quantas chamadas couberam em cada faixa de tempo: dá para achar
    o p95 aproximado sem guardar cada chamada."""

    __tablename__ = "metricas_minuto"

    minuto: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    origem: Mapped[str] = mapped_column(String(20), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(120), primary_key=True)
    status: Mapped[int] = mapped_column(Integer, primary_key=True)
    qtd: Mapped[int] = mapped_column(Integer, default=0)
    soma_ms: Mapped[float] = mapped_column(Float, default=0)
    max_ms: Mapped[float] = mapped_column(Float, default=0)
    ate_50ms: Mapped[int] = mapped_column(Integer, default=0)
    ate_100ms: Mapped[int] = mapped_column(Integer, default=0)
    ate_250ms: Mapped[int] = mapped_column(Integer, default=0)
    ate_500ms: Mapped[int] = mapped_column(Integer, default=0)
    ate_1000ms: Mapped[int] = mapped_column(Integer, default=0)
    ate_2500ms: Mapped[int] = mapped_column(Integer, default=0)
    ate_5000ms: Mapped[int] = mapped_column(Integer, default=0)
    acima: Mapped[int] = mapped_column(Integer, default=0)
