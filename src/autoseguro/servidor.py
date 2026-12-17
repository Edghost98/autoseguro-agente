"""Webhook HTTP.

    uv run uvicorn autoseguro.servidor:criar_app --factory --port 8080

Limites conhecidos: as conversas ficam em memoria (um processo so, perdidas ao reiniciar)
e nao ha autenticacao. Nao exponha na internet assim.
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field, field_validator

from .agente import Agente, Conversa, Tipo
from .config import criar_agente


class Entrada(BaseModel):
    conversa_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", description="ID opaco; nao use o telefone")
    mensagem_id: str = Field(min_length=1, max_length=200)
    tipo: Tipo = "text"
    texto: str = Field("", max_length=4000)

    @field_validator("conversa_id")
    @classmethod
    def _recusar_telefone(cls, valor: str) -> str:
        # O ID vai para o log sem mascara.
        if valor.isdigit():
            raise ValueError("use um ID opaco, nao um telefone ou documento")
        return valor


@dataclass
class _Sessao:
    conversa: Conversa
    trava: threading.Lock = field(default_factory=threading.Lock)
    respondidas: dict[str, dict[str, Any]] = field(default_factory=dict)


def criar_app(agente: Agente | None = None) -> FastAPI:
    agente = agente or criar_agente()
    sessoes: dict[str, _Sessao] = {}
    trava = threading.Lock()
    app = FastAPI(title="AutoSeguro Agente")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/mensagens")
    def mensagens(e: Entrada) -> dict[str, Any]:
        with trava:
            s = sessoes.setdefault(e.conversa_id, _Sessao(Conversa(id=e.conversa_id)))
        with s.trava:  # uma mensagem por vez em cada conversa
            # Webhooks reenviam: a mesma mensagem devolve a mesma resposta, sem novo processamento.
            if e.mensagem_id not in s.respondidas:
                r = agente.responder(s.conversa, e.texto, e.tipo)
                s.respondidas[e.mensagem_id] = {
                    "mensagens": r.mensagens,
                    "handoff": asdict(r.handoff) if r.handoff else None,
                    "encerrada": r.encerrada,
                }
            return s.respondidas[e.mensagem_id]

    return app
