"""Monta o agente a partir das variaveis de ambiente (ver .env.example)."""
from __future__ import annotations

import os
from pathlib import Path

import anthropic
from dotenv import load_dotenv

from .agente import MODELO_PADRAO, Agente
from .quote_client import QuoteClient
from .rastreio import Rastreio


def criar_agente() -> Agente:
    load_dotenv()
    return Agente(
        llm=anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY") or None, timeout=30.0),
        quotes=QuoteClient(os.getenv("QUOTE_API_URL", "http://localhost:8000")),
        rastreio=Rastreio(Path(os.getenv("AUTOSEGURO_TRACE", "traces/eventos.jsonl"))),
        modelo=os.getenv("AUTOSEGURO_MODELO", MODELO_PADRAO),
    )
