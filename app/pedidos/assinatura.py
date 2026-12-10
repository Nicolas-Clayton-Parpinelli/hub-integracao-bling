"""Assinatura HMAC entre a loja e o hub (nos dois sentidos).

Quem envia assina `contexto + "\\n" + timestamp + "." + corpo` com um segredo que só a loja
e o hub conhecem. O contexto diz a direção e a rota (ex.: "hub->loja PUT /api/produtos/X"):
assim uma requisição capturada num sentido não serve para o outro, nem para outra rota.
Quem recebe recusa assinatura errada (alguém forjando) e timestamp com mais de 5 minutos
(alguém reenviando uma requisição antiga que capturou).
"""

import hashlib
import hmac
import time

TOLERANCIA_S = 300
LOJA_PARA_HUB = "loja->hub"


def _mac(segredo: str, contexto: str, ts: str, corpo: bytes) -> str:
    mensagem = contexto.encode() + b"\n" + ts.encode() + b"." + corpo
    return "sha256=" + hmac.new(segredo.encode(), mensagem, hashlib.sha256).hexdigest()


def assinar(
    segredo: str,
    corpo: bytes,
    timestamp: int | None = None,
    contexto: str = LOJA_PARA_HUB,
    prefixo: str = "X-Loja",
) -> dict[str, str]:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    return {
        f"{prefixo}-Timestamp": ts,
        f"{prefixo}-Assinatura": _mac(segredo, contexto, ts, corpo),
    }


def verificar(
    segredo: str,
    corpo: bytes,
    timestamp: str,
    assinatura: str,
    agora=None,
    contexto: str = LOJA_PARA_HUB,
) -> bool:
    if not segredo or not timestamp or not assinatura:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    agora = time.time() if agora is None else agora
    if abs(agora - ts) > TOLERANCIA_S:
        return False
    # Em bytes: com str, um cabeçalho não ASCII fazia o compare_digest levantar TypeError (500).
    return hmac.compare_digest(
        _mac(segredo, contexto, str(ts), corpo).encode(), assinatura.encode()
    )
