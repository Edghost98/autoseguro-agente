"""Exporta as sessoes do Claude Code para ai-logs/, sem segredos nem dados de conta.

    uv run python scripts/exportar_ai_logs.py ~/.claude/projects/<slug-do-projeto>

Mantem as mensagens do usuario e do assistente, com chamadas de ferramenta e resultados.
Descarta os metadados internos do Claude Code. Os valores a ocultar sao descobertos no proprio
log e no .env, para nao precisarem aparecer neste arquivo.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

RAIZ = Path(__file__).resolve().parent.parent
SAIDA = RAIZ / "ai-logs"


def segredos(linhas: list[dict[str, Any]]) -> dict[str, str]:
    achados: dict[str, str] = {}
    for x in linhas:
        for campo in ("accountUuid", "organizationUuid"):
            if x.get(campo):
                achados[x[campo]] = "[ID_DE_CONTA]"
        if x.get("type") == "attachment":
            contexto = (x.get("attachment") or {}).get("context")
            for email in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", str(contexto or "")):
                achados[email.rstrip(".")] = "[EMAIL_DO_AUTOR]"
                achados[email.split("@")[0]] = "[EMAIL_DO_AUTOR]"
    env = RAIZ / ".env"
    if env.exists():
        for linha in env.read_text().splitlines():
            chave, _, valor = linha.partition("=")
            if valor.strip() and re.search(r"KEY|TOKEN|SECRET", chave):
                achados[valor.strip()] = "[SEGREDO]"
    achados[Path.home().name] = "usuario"
    return achados


def blocos(x: dict[str, Any]) -> list[dict[str, Any]]:
    conteudo = x["message"]["content"]
    if isinstance(conteudo, str):
        conteudo = [{"type": "text", "text": conteudo}]
    if x.get("isMeta"):
        return [{"type": "text", "text": "[Documentação de skill do Claude Code carregada aqui; texto omitido]"}]
    # O raciocinio interno fica de fora; texto, ferramentas e resultados sao mantidos.
    return [b for b in conteudo if b["type"] not in ("thinking", "redacted_thinking")]


def em_markdown(b: dict[str, Any]) -> str:
    if b["type"] == "text":
        return b["text"]
    if b["type"] == "tool_use":
        corpo, titulo = json.dumps(b["input"], ensure_ascii=False, indent=1).replace("\\n", "\n"), f"Ferramenta: {b['name']}"
    else:
        c = b.get("content", "")
        corpo = c if isinstance(c, str) else "\n".join(y.get("text", "") for y in c)
        titulo = "Resultado"
    return f"<details><summary>{titulo}</summary>\n\n`````\n{corpo}\n`````\n</details>"


def main() -> None:
    SAIDA.mkdir(exist_ok=True)
    for arquivo in sorted(Path(sys.argv[1]).expanduser().glob("*.jsonl")):
        linhas = [json.loads(x) for x in arquivo.read_text(encoding="utf-8").splitlines() if x.strip()]
        ocultar = sorted(segredos(linhas).items(), key=lambda kv: -len(kv[0]))

        def limpar(s: str) -> str:
            for valor, rotulo in ocultar:
                s = s.replace(valor, rotulo)
            return re.sub(r"sk-ant-[\w-]{20,}", "[SEGREDO]", s)

        jsonl, md = [], [f"# Sessão {arquivo.stem}\n"]
        for x in linhas:
            if x.get("type") not in ("user", "assistant") or not (bs := blocos(x)):
                continue
            jsonl.append(json.dumps({"type": x["type"], "timestamp": x.get("timestamp"), "content": bs}, ensure_ascii=False))
            autor = "Claude" if x["type"] == "assistant" else "Ferramenta" if bs[0]["type"] == "tool_result" else "Usuário"
            md.append(f"## {autor}\n\n" + "\n\n".join(map(em_markdown, bs)) + "\n")

        for sufixo, texto in ((".jsonl", "\n".join(jsonl) + "\n"), (".md", "\n".join(md))):
            limpo = limpar(texto)
            assert not any(v in limpo for v, _ in ocultar), "sobrou dado sensivel"
            (SAIDA / f"claude-code-{arquivo.stem[:8]}{sufixo}").write_text(limpo, encoding="utf-8")
        print(f"{arquivo.stem[:8]}: {len(jsonl)} mensagens, {len(ocultar)} valores ocultados")


if __name__ == "__main__":
    main()
