"""Assinatura HMAC dos webhooks da loja.

A loja assina `timestamp + "." + corpo` com um segredo que só ela e o hub conhecem.
O hub recusa assinatura errada (alguém forjando pedido) e timestamp com mais de
5 minutos (alguém reenviando uma requisição antiga que capturou).
"""

import hashlib
import hmac
import time

TOLERANCIA_S = 300


def assinar(segredo: str, corpo: bytes, timestamp: int | None = None) -> dict[str, str]:
    ts = str(int(time.time()) if timestamp is None else timestamp)
    mac = hmac.new(segredo.encode(), ts.encode() + b"." + corpo, hashlib.sha256).hexdigest()
    return {"X-Loja-Timestamp": ts, "X-Loja-Assinatura": f"sha256={mac}"}


def verificar(segredo: str, corpo: bytes, timestamp: str, assinatura: str, agora=None) -> bool:
    if not segredo or not timestamp or not assinatura:
        return False
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    agora = time.time() if agora is None else agora
    if abs(agora - ts) > TOLERANCIA_S:
        return False
    esperado = assinar(segredo, corpo, ts)["X-Loja-Assinatura"]
    return hmac.compare_digest(esperado, assinatura)
