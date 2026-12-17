"""Tudo que o codigo (e nao o LLM) diz ao lead, mais a trava de valores."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation

from .quote_client import Catalogo, Cotacao

COBERTURAS = {
    "colisao": "colisão", "roubo": "roubo", "furto": "furto", "terceiros": "danos a terceiros",
    "vidros": "vidros", "carro_reserva": "carro reserva", "assistencia_24h": "assistência 24h",
}

HANDOFF = {
    "pediu_humano": "Claro! Vou te passar para uma pessoa do nosso time, que continua o atendimento por aqui.",
    "aceitou_proposta": "Ótimo! Vou te passar para uma pessoa do nosso time, que confere os dados e cuida da contratação por aqui.",
    "pediu_desconto": "Entendo. Eu não consigo negociar valores, então vou te passar para uma pessoa do nosso time avaliar com você.",
    "fora_do_escopo": "Isso precisa de uma pessoa do nosso time. Já estou te encaminhando, e o atendimento continua por aqui.",
    "api_indisponivel": "Nosso sistema de cotação está instável agora, e eu prefiro não te passar um valor sem confirmação. Já encaminhei seus dados para uma pessoa do nosso time, que continua por aqui.",
    "pedido_rejeitado": "Não consegui concluir sua cotação no sistema. Já encaminhei para uma pessoa do nosso time, que continua por aqui.",
    "recusa_ambigua": "O sistema não conseguiu cotar esse perfil automaticamente. Vou pedir para uma pessoa do nosso time avaliar seu caso e continuar por aqui.",
    "dados_insuficientes": "Para não te prender aqui, vou te passar para uma pessoa do nosso time, que te ajuda a concluir a cotação.",
    "midia_nao_processada": "Eu não consigo abrir áudios, imagens ou documentos. Vou te passar para uma pessoa do nosso time, que continua por aqui.",
    "cotacao_divergente": "Encontrei uma inconsistência no cálculo da sua cotação e prefiro não te passar um valor sem confirmação. Já encaminhei para uma pessoa do nosso time, que continua por aqui.",
    "falha_llm": "Tive um problema técnico aqui. Vou te passar para uma pessoa do nosso time, que continua o atendimento.",
}


ENCERRAMENTO = {
    "menor_de_18": "Para contratar um seguro é preciso ter 18 anos ou mais, então não consigo seguir com a cotação por aqui. Peça para um adulto, maior de 18 anos, fazer a cotação com a gente. Obrigado pelo contato!",
}


def brl(valor: Decimal) -> str:
    return "R$ " + f"{valor:,.2f}".translate(str.maketrans(",.", ".,"))


def proposta(c: Cotacao, inicio: dt.date | None) -> str:
    linhas = [
        f"*Plano {c.plano_nome}: {brl(c.premio_mensal)} por mês*",
        f"• Coberturas: {', '.join(COBERTURAS.get(x, x) for x in c.coberturas)}",
        f"• Franquia: {brl(c.franquia)}",
    ]
    if c.carencia.coberturas:
        nomes = " e ".join(COBERTURAS.get(x, x) for x in c.carencia.coberturas)
        if inicio:
            vale = inicio + dt.timedelta(days=c.carencia.dias)
            linhas.append(f"• Carência: {nomes} passam a valer em {vale:%d/%m/%Y}, {c.carencia.dias} dias após o início")
        else:
            linhas.append(f"• Carência: {nomes} só passam a valer {c.carencia.dias} dias após o início da vigência")
    if inicio:
        linhas.append(f"• Início: {inicio:%d/%m/%Y}")
    if p := c.primeiro_pagamento_pro_rata:
        linhas.append(
            f"• Primeiro pagamento: {brl(p.valor_primeiro_pagamento)}, proporcional a "
            f"{p.dias_cobrados} de {p.dias_no_mes} dias. Depois, {brl(c.premio_mensal)} por mês"
        )
    elif not inicio:
        linhas.append("• Se começar no meio do mês, o primeiro pagamento é proporcional aos dias restantes")
    return "\n".join(linhas)


def recusa(motivo: str) -> str:
    return (
        f"Infelizmente não conseguimos oferecer o seguro neste caso. Motivo: {motivo} "
        "Obrigado pelo interesse! Se algum dado estiver errado ou se quiser cotar outro veículo, é só me dizer."
    )


_VALOR = re.compile(r"R\$\s*(\d[\d.,]*)|(\d[\d.,]*)\s*(?:reais|conto|pila)|(?<![\d.,])(\d[\d.]*,\d{2})(?!\d)", re.I)


def valores_nao_autorizados(texto: str, autorizados: set[Decimal]) -> list[str]:
    """Valores em dinheiro ou percentuais escritos pelo LLM que nao vieram da API."""
    ruins = re.findall(r"\d+(?:[.,]\d+)?\s*%", texto)
    for m in _VALOR.finditer(texto):
        bruto = next(g for g in m.groups() if g).rstrip(".,")
        if _decimal(bruto) not in autorizados:
            ruins.append(m.group().strip())
    return ruins


def _decimal(s: str) -> Decimal | None:
    if "," in s or re.fullmatch(r"\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "").replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def autorizados(cotacoes: list[Cotacao], catalogo: Catalogo | None) -> set[Decimal]:
    valores = {p.franquia for p in catalogo.planos} if catalogo else set()
    for c in cotacoes:
        valores |= {c.premio_mensal, c.franquia}
        if c.primeiro_pagamento_pro_rata:
            valores.add(c.primeiro_pagamento_pro_rata.valor_primeiro_pagamento)
    return valores
