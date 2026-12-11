"""Entrega dos avisos (webhooks) do Bling falso, imitando as regras do Bling real:

- assinatura X-Bling-Signature-256 = 'sha256=' + HMAC-SHA256(client secret, corpo) em hex;
- só conta como entregue um 2xx em até 5 s; senão tenta de novo com espera crescente;
- depois de muitas falhas seguidas, DESATIVA o webhook daquele recurso (no real, após 3 dias;
  aqui, após poucas tentativas, para dar para ver na demonstração);
- modos de caos: cada aviso repetido N vezes ao mesmo tempo e lote entregue fora de ordem.
"""

import hashlib
import hmac
import json
import threading
import time
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import httpx2

ESPERA_ENTRE_TENTATIVAS_S = (1, 2, 4, 8)  # depois disso, desativa


def assinar(segredo: str, corpo: bytes) -> str:
    return "sha256=" + hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()


def _enviar_http(url: str, corpo: bytes, cabecalhos: dict) -> int:
    try:
        return httpx2.post(url, content=corpo, headers=cabecalhos, timeout=5).status_code
    except httpx2.HTTPError:
        return 0


class Emissor:
    def __init__(
        self,
        estado: Callable,
        url: str,
        segredo: str,
        enviar: Callable[[str, bytes, dict], int] = _enviar_http,
        relogio: Callable[[], float] = time.monotonic,
    ):
        self._estado = estado  # função: o estado pode ser trocado por /_reset
        self.url, self.segredo, self._enviar, self._relogio = url, segredo, enviar, relogio
        self.reentregas: list[tuple[float, int, dict]] = []  # (quando, tentativa, envelope)
        self.desativados: set[str] = set()
        self.registro: deque = deque(maxlen=200)
        self._trava = threading.Lock()

    def pendentes(self) -> int:
        """Avisos ainda por sair: na saída, aguardando nova tentativa ou sendo entregues agora.
        Com 0, o e2e sabe que nada mais vai chegar ao hub (sem precisar de "sleep")."""
        est = self._estado()
        with est.trava:
            na_saida = len(est.saida)
        return na_saida + len(self.reentregas) + int(self._trava.locked())

    def _entregar(self, envelope: dict, copias: int) -> list[int]:
        corpo = json.dumps(envelope, ensure_ascii=False).encode()
        cabecalhos = {
            "Content-Type": "application/json",
            "X-Bling-Signature-256": assinar(self.segredo, corpo),
        }
        if copias == 1:
            return [self._enviar(self.url, corpo, cabecalhos)]
        with ThreadPoolExecutor(max_workers=min(copias, 16)) as pool:
            return list(
                pool.map(lambda _: self._enviar(self.url, corpo, cabecalhos), range(copias))
            )

    def entregar_pendentes(self) -> int:
        """Entrega o que está na saída e as reentregas vencidas. Devolve quantos avisos tentou."""
        with self._trava:
            est = self._estado()
            with est.trava:
                lote = [(0, e) for e in est.saida]
                est.saida.clear()
                copias = est.caos.duplicar_webhooks
                embaralhar = est.caos.embaralhar_webhooks
            agora = self._relogio()
            vencidas = [(t, e) for (q, t, e) in self.reentregas if q <= agora]
            self.reentregas = [r for r in self.reentregas if r[0] > agora]
            lote = vencidas + lote
            if embaralhar:
                lote.reverse()

            for tentativa, envelope in lote:
                recurso = envelope["event"].split(".", 1)[0]
                if recurso in self.desativados:
                    self.registro.append(
                        {"event": envelope["event"], "resultado": "webhook desativado"}
                    )
                    continue
                # Um aviso pode pedir as próprias cópias (botão "mesmo aviso 50 vezes" do painel),
                # sem ligar a duplicação para todos os avisos daquele momento.
                status = self._entregar(envelope, envelope.pop("_copias", copias))
                ok = any(200 <= s < 300 for s in status)
                self.registro.append(
                    {
                        "eventId": envelope["eventId"],
                        "event": envelope["event"],
                        "tentativa": tentativa + 1,
                        "status": status,
                    }
                )
                if ok:
                    continue
                if tentativa < len(ESPERA_ENTRE_TENTATIVAS_S):
                    espera = ESPERA_ENTRE_TENTATIVAS_S[tentativa]
                    self.reentregas.append((self._relogio() + espera, tentativa + 1, envelope))
                else:
                    self.desativados.add(recurso)
                    self.registro.append(
                        {
                            "event": envelope["event"],
                            "resultado": f"webhook de '{recurso}' desativado",
                        }
                    )
            return len(lote)

    def rodar(self, parar: threading.Event, intervalo: float = 0.2) -> None:
        while not parar.is_set():
            try:
                self.entregar_pendentes()
            except Exception:  # o simulador nunca para por causa de um aviso
                pass
            parar.wait(intervalo)
