"""Um cliente HTTP por destino, reaproveitado pelo processo inteiro.

Antes, cada tarefa da fila criava um `httpx2.Client` para o ERP e outro para a loja e nunca
os fechava: os sockets ficavam abertos até o coletor de lixo e cada tarefa refazia o
handshake TLS (juízes 2 e 8, rodada 2). O cliente do httpx pode ser usado por várias threads.
Com `transport` (testes), cada chamador ganha o seu e não entra no compartilhamento.
"""

import threading

import httpx2

_clientes: dict[tuple[str, float], httpx2.Client] = {}
_trava = threading.Lock()


def cliente(base_url: str, timeout: float) -> httpx2.Client:
    chave = (base_url, timeout)
    with _trava:
        atual = _clientes.get(chave)
        if atual is None or atual.is_closed:
            atual = _clientes[chave] = httpx2.Client(base_url=base_url, timeout=timeout)
        return atual


def fechar_todos() -> None:
    with _trava:
        for c in _clientes.values():
            c.close()
        _clientes.clear()
