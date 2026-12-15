"""Mascaramento de dados pessoais.

- `mascarar_para_llm`: tira o que a cotacao nao usa (CPF, e-mail, telefone, placa).
  O CEP passa, porque define o preco.
- `mascarar_para_log`: tira tambem o CEP, deixando o prefixo de 2 digitos que define o agravo.

Limite conhecido: nomes proprios e enderecos em texto livre nao sao detectados.
"""
from __future__ import annotations

import re
from typing import Any

_PADROES = [
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[EMAIL]"),
    (re.compile(r"(?<!\d)\d{3}[.\s]?\d{3}[.\s]?\d{3}[-\s]?\d{2}(?!\d)"), "[CPF]"),
    # Celular com DDD; depois fixo, que exige parenteses ou hifen para nao confundir
    # "35 26703384" (idade e CEP) com telefone.
    (re.compile(r"(?<!\d)(?:\+?55\s?)?\(?\d{2}\)?[\s-]?9\d{4}[-\s]?\d{4}(?!\d)"), "[TELEFONE]"),
    (re.compile(r"(?<!\d)(?:\+?55\s?)?(?:\(\d{2}\)\s?\d{4}[-\s]?|\d{2}\s?\d{4}-)\d{4}(?!\d)"), "[TELEFONE]"),
    # Placa Mercosul; depois a antiga, sem confundir com "GOL 2018".
    (re.compile(r"\b[A-Za-z]{3}-?\d[A-Za-z]\d{2}\b"), "[PLACA]"),
    (re.compile(r"\b(?:[A-Za-z]{3}-\d{4}|[A-Z]{3}(?!19|20)\d{4})\b"), "[PLACA]"),
]
# IDs gerados por nos ou pelo provedor. Sao hexadecimais e podem conter 8 digitos seguidos,
# que pareceriam um CEP; mascara-los quebraria a correlacao entre eventos.
_IDS = {"cotacao_id", "request_id"}
_CEP = re.compile(r"(?<!\d)(\d{2})\.?\d{3}[-\s]?\d{3}(?!\d)")


def mascarar_para_llm(texto: str) -> str:
    for padrao, rotulo in _PADROES:
        texto = padrao.sub(rotulo, texto)
    return texto


def mascarar_para_log(valor: Any) -> Any:
    """Aceita texto ou estruturas aninhadas."""
    if isinstance(valor, str):
        return _CEP.sub(r"\1***-***", mascarar_para_llm(valor))
    if isinstance(valor, dict):
        return {k: v if k in _IDS else mascarar_para_log(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [mascarar_para_log(v) for v in valor]
    return valor
