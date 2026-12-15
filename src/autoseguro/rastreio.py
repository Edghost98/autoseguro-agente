"""Trilha de eventos em JSONL: uma linha por acontecimento, ligada por `conversa_id`."""
from __future__ import annotations

import datetime as dt
import json
import threading
from pathlib import Path
from typing import Any

from .privacidade import mascarar_para_log


class Rastreio:
    def __init__(self, arquivo: Path | None = None):
        """Sem arquivo, guarda so em memoria (testes)."""
        self._arquivo = arquivo
        self._trava = threading.Lock()
        self.eventos: list[dict[str, Any]] = []
        if arquivo:
            arquivo.parent.mkdir(parents=True, exist_ok=True)

    def registrar(self, conversa_id: str, turno: int, evento: str, **dados: Any) -> None:
        # Tudo passa pela mascara aqui, para nenhum ponto de chamada precisar lembrar disso.
        linha = {
            "ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds"),
            "conversa_id": conversa_id,
            "turno": turno,
            "evento": evento,
            **mascarar_para_log(dados),
        }
        with self._trava:
            if self._arquivo is None:
                self.eventos.append(linha)
                return
            with self._arquivo.open("a", encoding="utf-8") as f:
                f.write(json.dumps(linha, ensure_ascii=False, default=str) + "\n")
