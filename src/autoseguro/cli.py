"""Chat no terminal.

    uv run autoseguro                        # interativo
    uv run autoseguro --roteiro arquivo.txt  # uma mensagem do lead por linha

Para simular midia, comece a linha com [audio], [image] ou [document].
"""
from __future__ import annotations

import argparse
import re
import uuid
from collections.abc import Iterator
from pathlib import Path

from .agente import Conversa
from .config import criar_agente


def _mensagens(roteiro: Path | None) -> Iterator[str]:
    if roteiro:
        for linha in roteiro.read_text(encoding="utf-8").splitlines():
            if linha.strip():
                print(f"\nLead: {linha}")
                yield linha
        return
    while True:
        try:
            linha = input("\nLead: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if linha:
            yield linha


def main() -> None:
    ap = argparse.ArgumentParser(description="Conversa com o agente da AutoSeguro")
    ap.add_argument("--roteiro", type=Path, help="arquivo com uma mensagem do lead por linha")
    args = ap.parse_args()

    agente = criar_agente()
    conversa = Conversa(id=f"conv_{uuid.uuid4().hex[:12]}")
    print(f"Conversa {conversa.id}. Ctrl+D encerra.")
    for texto in _mensagens(args.roteiro):
        m = re.match(r"\[(audio|image|document)\]", texto)
        r = agente.responder(conversa, texto, m.group(1) if m else "text")
        for msg in r.mensagens:
            print(f"\nAgente: {msg}")
        if r.encerrada:
            print("\n--- Conversa encerrada pelo agente ---")
            return
        if r.handoff:
            print(f"\n--- Encaminhado para humano: {r.handoff.motivo} ---\n{r.handoff.resumo}")
            if r.handoff.motivo == "falha_llm":
                print("Causa técnica: veja o último evento \"llm\" na trilha (traces/eventos.jsonl).")
            for x in r.handoff.recusas:
                print(f"Recusa anterior: {x['motivo']} Dados: {x['dados']}")
            return


if __name__ == "__main__":
    main()
