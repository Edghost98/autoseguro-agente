"""Conta local da tabela /planos, comparada com a logica real da API."""
import datetime as dt
import random
from decimal import Decimal

import pytest
from app import quote_logic

from autoseguro import regras
from autoseguro.quote_client import Catalogo, Cotacao, PedidoCotacao

CAT = Catalogo.model_validate(quote_logic.load_plans())
HOJE = dt.date.today()  # a API tambem usa a data de hoje


def pedido(**kw):
    base = {"plano_id": "premium", "idade": 35, "veiculo_ano": HOJE.year - 18, "cep": "26703-384"}
    return PedidoCotacao(**(base | kw))


def dia_do_proximo_mes(dia):
    return (HOJE.replace(day=1) + dt.timedelta(days=32)).replace(day=dia)


def test_corolla_de_18_anos_no_premium_em_cep_de_risco():
    e = regras.esperado(CAT, pedido(), HOJE)
    assert e.premio_mensal == Decimal("640.71")  # 339,90 x 1,45 x 1,30
    assert e.multiplicadores == {"faixa_etaria": 1.0, "idade_veiculo": 1.45, "regiao": 1.3}


@pytest.mark.parametrize("anos, multiplicador", [(0, 1.0), (5, 1.0), (6, 1.15), (10, 1.15), (11, 1.45), (20, 1.45)])
def test_faixas_de_idade_do_veiculo(anos, multiplicador):
    e = regras.esperado(CAT, pedido(veiculo_ano=HOJE.year - anos), HOJE)
    assert e.multiplicadores["idade_veiculo"] == multiplicador


def test_veiculo_com_mais_de_20_anos_e_recusado_e_a_conta_vira_no_ano_novo():
    assert regras.recusa_prevista(CAT, 35, 2006, dt.date(2026, 12, 31)) is None
    assert regras.recusa_prevista(CAT, 35, 2006, dt.date(2027, 1, 1)) == "Veiculo com mais de 20 anos nao e aceito."
    assert regras.recusa_prevista(CAT, None, HOJE.year - 21, HOJE) == "Veiculo com mais de 20 anos nao e aceito."


def test_idade_acima_de_75_e_recusada():
    assert regras.recusa_prevista(CAT, 75, None, HOJE) is None
    assert regras.recusa_prevista(CAT, 76, None, HOJE) == "Idade acima do limite de aceitacao (75 anos)."


def test_ano_futuro_fica_para_a_api_decidir():
    assert regras.recusa_prevista(CAT, 35, HOJE.year + 1, HOJE) is None
    assert regras.esperado(CAT, pedido(veiculo_ano=HOJE.year + 1), HOJE) is None


@pytest.mark.parametrize("cep, multiplicador", [
    ("07000-000", 1.3), ("08000-000", 1.3), ("21000-000", 1.3), ("26703-384", 1.3), ("59000-000", 1.3),
    ("01310-100", 1.0), ("20040-002", 1.0), ("70000-000", 1.0),
])
def test_agravo_pelo_prefixo_do_cep(cep, multiplicador):
    assert regras.esperado(CAT, pedido(cep=cep), HOJE).multiplicadores["regiao"] == multiplicador


def test_pro_rata_so_fora_do_dia_1():
    assert regras.esperado(CAT, pedido(data_inicio=dia_do_proximo_mes(1)), HOJE).primeiro_pagamento is None
    inicio = dia_do_proximo_mes(15)
    e = regras.esperado(CAT, pedido(data_inicio=inicio), HOJE)
    no_mes = (dia_do_proximo_mes(28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
    assert e.dias_cobrados == no_mes.day - 14
    assert e.carencia_coberturas == ["roubo", "furto"] and e.carencia_dias == 30
    assert regras.fim_da_carencia(dt.date(2026, 12, 20), 30) == dt.date(2027, 1, 19)


def test_conta_local_igual_a_da_api_em_1000_perfis():
    rnd, conferidas = random.Random(7), 0
    for _ in range(1000):
        p = pedido(
            plano_id=rnd.choice(["essencial", "completo", "premium"]),
            idade=rnd.randint(18, 90),
            veiculo_ano=HOJE.year - rnd.randint(-1, 25),
            cep=f"{rnd.randint(1, 99):02d}{rnd.randint(0, 999999):06d}",
            data_inicio=rnd.choice([None, HOJE + dt.timedelta(days=rnd.randint(0, 400))]),
        )
        try:
            api = quote_logic.cotar(p.model_dump(mode="json"))
        except quote_logic.CotacaoRecusada as e:
            assert regras.esperado(CAT, p, HOJE) is None
            local = regras.recusa_prevista(CAT, p.idade, p.veiculo_ano, HOJE)
            assert local in (e.motivo, None)  # None: recusa sem regra explicita, fica com a API
            continue
        assert regras.divergencias(CAT, p, Cotacao.model_validate(api), HOJE) == []
        conferidas += 1
    assert conferidas > 500


@pytest.mark.parametrize("campo, valor, rotulo", [
    ("premio_mensal", 199.9, "mensalidade"),
    ("franquia", 100, "franquia"),
    ("carencia", {"coberturas": ["roubo"], "dias": 15}, "carência"),
    ("primeiro_pagamento_pro_rata", None, "primeiro pagamento"),
])
def test_detecta_cotacao_divergente(campo, valor, rotulo):
    p = pedido(data_inicio=dia_do_proximo_mes(15))
    api = quote_logic.cotar(p.model_dump(mode="json")) | {campo: valor}
    dif = regras.divergencias(CAT, p, Cotacao.model_validate(api), HOJE)
    assert any(rotulo in d for d in dif)
