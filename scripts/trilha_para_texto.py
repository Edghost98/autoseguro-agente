"""Transforma uma trilha de eventos (JSONL) em transcricao legivel, uma conversa por bloco.

    uv run python scripts/trilha_para_texto.py exemplos/minha-conversa.trace.jsonl > exemplos/minha-conversa.txt

A transcricao vem da trilha, entao os dados pessoais saem mascarados como nela.
"""
from __future__ import annotations

import json
import sys
from collections import defaultdict


def main() -> None:
    conversas: dict[str, list[dict]] = defaultdict(list)
    with open(sys.argv[1], encoding="utf-8") as f:
        for linha in f:
            if linha.strip():
                e = json.loads(linha)
                conversas[e["conversa_id"]].append(e)

    for n, (cid, eventos) in enumerate(conversas.items(), 1):
        print(f"{'=' * 70}\nConversa {n}: {cid} (início {eventos[0]['ts'][:16].replace('T', ' ')} UTC)\n{'=' * 70}")
        for e in eventos:
            match e["evento"]:
                case "mensagem_lead":
                    print(f"\nLead: {e['texto']}")
                case "mensagem_agente":
                    print(f"\nAgente: {e['texto']}")
                case "cotacao":
                    preco = f", R$ {e['premio_mensal']}" if e["premio_mensal"] else ""
                    print(f"\n  [cotação {e['pedido']['plano_id']}: {e['resultado']}{preco}, "
                          f"{e['tentativas']} tentativa(s), conferência: {e['conferencia']}]")
                case "recusa":
                    print(f"\n  [recusa pela {e['origem']}: {e['motivo']}]")
                case "handoff":
                    print(f"\n--- Encaminhado para humano: {e['motivo']} ---\n{e['resumo']}")
                case "conversa_encerrada":
                    print(f"\n--- Conversa encerrada pelo agente: {e['motivo']} ---")
        print()


if __name__ == "__main__":
    main()
