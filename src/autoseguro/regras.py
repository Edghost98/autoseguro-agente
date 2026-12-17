"""Regras da tabela `/planos`, aplicadas pelo proprio agente.

O preco que o lead ve continua vindo so da API. Esta conta serve para:
- recusar antes de chamar a API o que a tabela recusa explicitamente, mesmo com a API fora;
- conferir cada cotacao: se a API divergir da tabela, o agente nao mostra o preco.

A conta replica a da API, inclusive em ponto flutuante e na ordem das multiplicacoes,
para comparar centavo a centavo. Casos que a tabela nao cobre ficam para a API decidir.
"""
from __future__ import annotations

import datetime as dt
from calendar import monthrange
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .quote_client import Catalogo, Cotacao, PedidoCotacao

CENTAVO = Decimal("0.01")


@dataclass(frozen=True)
class Esperado:
    premio_mensal: Decimal
    franquia: Decimal
    coberturas: list[str]
    multiplicadores: dict[str, float]
    carencia_coberturas: list[str]
    carencia_dias: int
    primeiro_pagamento: Decimal | None  # None quando a vigencia comeca no dia 1 ou sem data
    dias_cobrados: int | None


def idade_do_veiculo(veiculo_ano: int, hoje: dt.date) -> int:
    """Como na API: diferenca de anos-calendario, sem olhar mes nem data de inicio."""
    return hoje.year - veiculo_ano


def _faixa(faixas: list[dict[str, Any]], valor: int, minimo: str, maximo: str) -> dict[str, Any] | None:
    return next((f for f in faixas if f[minimo] <= valor <= f[maximo]), None)


def _faixas(cat: Catalogo, idade: int | None, veiculo_ano: int | None, hoje: dt.date):
    r = cat.regras
    fi = None if idade is None else _faixa(r["faixa_etaria"], idade, "idade_min", "idade_max")
    fv = None if veiculo_ano is None else _faixa(
        r["idade_veiculo"], idade_do_veiculo(veiculo_ano, hoje), "anos_min", "anos_max")
    return fi, fv


def recusa_prevista(cat: Catalogo, idade: int | None, veiculo_ano: int | None, hoje: dt.date) -> str | None:
    """Motivo, quando a tabela recusa explicitamente. Aceita dados parciais."""
    for f in _faixas(cat, idade, veiculo_ano, hoje):
        if f and f.get("recusar"):
            return f["motivo"]
    return None


def esperado(cat: Catalogo, p: PedidoCotacao, hoje: dt.date) -> Esperado | None:
    """Cotacao segundo a tabela, ou None se a tabela recusa ou nao cobre o perfil."""
    plano = next((x for x in cat.planos if x.id == p.plano_id), None)
    fi, fv = _faixas(cat, p.idade, p.veiculo_ano, hoje)
    if plano is None or fi is None or fv is None or fi.get("recusar") or fv.get("recusar"):
        return None

    regiao = cat.regras["regiao_cep"]
    m = {
        "faixa_etaria": fi["multiplicador"],
        "idade_veiculo": fv["multiplicador"],
        "regiao": regiao["multiplicador"] if p.cep[:2] in regiao["prefixos_alto_risco"] else 1.0,
    }
    premio = round(float(plano.base_mensal) * m["faixa_etaria"] * m["idade_veiculo"] * m["regiao"], 2)

    primeiro, dias = None, None
    if p.data_inicio and p.data_inicio.day != 1:
        no_mes = monthrange(p.data_inicio.year, p.data_inicio.month)[1]
        dias = no_mes - p.data_inicio.day + 1
        primeiro = Decimal(str(round(premio * dias / no_mes, 2)))

    carencia = cat.regras["carencia"]
    return Esperado(
        premio_mensal=Decimal(str(premio)),
        franquia=plano.franquia,
        coberturas=plano.coberturas,
        multiplicadores=m,
        carencia_coberturas=[x for x in plano.coberturas if x in carencia["coberturas_com_carencia"]],
        carencia_dias=carencia["dias"],
        primeiro_pagamento=primeiro,
        dias_cobrados=dias,
    )


def divergencias(cat: Catalogo, p: PedidoCotacao, c: Cotacao, hoje: dt.date) -> list[str]:
    """Diferencas entre a cotacao da API e a tabela. Lista vazia: conferida."""
    e = esperado(cat, p, hoje)
    if e is None:
        return ["a tabela não prevê preço para este perfil"]
    pro_rata = c.primeiro_pagamento_pro_rata
    obtido_primeiro = pro_rata.valor_primeiro_pagamento if pro_rata else None
    checagens = [
        ("mensalidade", c.premio_mensal, e.premio_mensal),
        ("franquia", c.franquia, e.franquia),
        ("coberturas", c.coberturas, e.coberturas),
        ("coberturas com carência", c.carencia.coberturas, e.carencia_coberturas),
        ("dias de carência", c.carencia.dias, e.carencia_dias),
        ("primeiro pagamento", obtido_primeiro, e.primeiro_pagamento),
        ("dias cobrados no primeiro mês", pro_rata.dias_cobrados if pro_rata else None, e.dias_cobrados),
    ]
    return [f"{nome}: API {obtido}, tabela {previsto}" for nome, obtido, previsto in checagens
            if not _iguais(obtido, previsto)]


def _iguais(a: Any, b: Any) -> bool:
    if isinstance(a, Decimal) and isinstance(b, Decimal):
        return abs(a - b) < CENTAVO
    return a == b


def fim_da_carencia(inicio: dt.date, dias: int) -> dt.date:
    """Carencia contada da data de inicio da vigencia."""
    return inicio + dt.timedelta(days=dias)
