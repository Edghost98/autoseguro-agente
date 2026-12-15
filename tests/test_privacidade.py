import pytest

from autoseguro.privacidade import mascarar_para_llm, mascarar_para_log


@pytest.mark.parametrize("texto, esperado", [
    ("Tenho 35 anos, cep 26703-384, cpf 389.083.863-43", "Tenho 35 anos, cep 26703-384, cpf [CPF]"),
    ("38908386343", "[CPF]"),
    ("meu email é ana.s_1@bol.com.br e o whats +55 21 97224-2584", "meu email é [EMAIL] e o whats [TELEFONE]"),
    ("(11) 3333-4444", "[TELEFONE]"),
    ("a placa é ABC1D23 se precisar", "a placa é [PLACA] se precisar"),
    ("abc-1234", "[PLACA]"),
])
def test_llm_nao_recebe_dado_desnecessario(texto, esperado):
    assert mascarar_para_llm(texto) == esperado


@pytest.mark.parametrize("texto", ["GOL 2018", "gol2018", "35 26703384", "R$ 1.234,56", "Corolla 2008"])
def test_preserva_dados_da_cotacao(texto):
    assert mascarar_para_llm(texto) == texto


def test_log_preserva_ids_que_parecem_cep():
    ids = {"cotacao_id": "cot_a02573036ff", "request_id": "req_b02573036cc"}
    assert mascarar_para_log({"cotacoes": [ids]}) == {"cotacoes": [ids]}


def test_log_esconde_cep_inclusive_aninhado():
    assert mascarar_para_log({"a": ["cep 26703-384", 35]}) == {"a": ["cep 26***-***", 35]}
