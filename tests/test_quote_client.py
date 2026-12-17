import datetime as dt
from decimal import Decimal

import httpx
import pytest
from pydantic import ValidationError

from autoseguro.quote_client import (
    ApiIndisponivel, Cotacao, CotacaoRecusada, PedidoCotacao, PedidoRejeitado,
    PoliticaRetry, QuoteClient,
)

OK = {
    "plano_id": "premium", "plano_nome": "Premium", "premio_mensal": 640.71,
    "franquia": 1500, "coberturas": ["colisao", "roubo", "furto"],
    "carencia": {"coberturas": ["roubo", "furto"], "dias": 30}, "moeda": "BRL",
}
PEDIDO = PedidoCotacao(plano_id="premium", idade=35, veiculo_ano=2008, cep="26703-384")


class Relogio:
    def __init__(self):
        self.agora = 0.0

    def __call__(self):
        return self.agora

    def dormir(self, s):
        self.agora += s


def cotar(*respostas, politica=PoliticaRetry(), duracao_chamada=0.0):
    """Roda o cliente com respostas roteirizadas; a ultima se repete. Tempo simulado."""
    relogio, tentativas, fila = Relogio(), [], list(respostas)

    def handler(request):
        relogio.agora += duracao_chamada
        item = fila.pop(0) if len(fila) > 1 else fila[0]
        if isinstance(item, Exception):
            raise item
        status, corpo = item
        return httpx.Response(status, json=corpo)

    with QuoteClient(transport=httpx.MockTransport(handler), politica=politica,
                     dormir=relogio.dormir, relogio=relogio) as c:
        return c.cotar(PEDIDO, tentativas.append), tentativas, relogio


def test_sucesso_preserva_preco_exato():
    r, tentativas, _ = cotar((200, OK))
    assert isinstance(r.desfecho, Cotacao)
    assert r.desfecho.premio_mensal == Decimal("640.71")
    assert [t.resultado for t in tentativas] == ["ok"]


@pytest.mark.parametrize("falha, rotulo", [
    ((500, {}), "http_500"), ((502, {}), "http_502"), ((503, {}), "http_503"),
    ((429, {}), "http_429"),
    (httpx.ReadTimeout("lento"), "timeout"), (httpx.ConnectError("fora"), "erro_rede"),
    ((200, {"premio_mensal": 1}), "resposta_invalida"),
    ((200, OK | {"premio_mensal": 0}), "resposta_invalida"),
    ((200, OK | {"plano_id": "essencial"}), "resposta_invalida"),
])
def test_falha_transitoria_se_recupera(falha, rotulo):
    r, tentativas, _ = cotar(falha, (200, OK))
    assert isinstance(r.desfecho, Cotacao)
    assert [t.resultado for t in tentativas] == [rotulo, "ok"]
    assert {t.cotacao_id for t in tentativas} == {r.cotacao_id}


def test_desiste_apos_o_limite_sem_preco():
    r, tentativas, _ = cotar((503, {}))
    assert r.desfecho == ApiIndisponivel("http_503")
    assert r.tentativas == len(tentativas) == 4


def test_respeita_prazo_total():
    politica = PoliticaRetry(max_tentativas=100, prazo_total_s=10)
    r, _, relogio = cotar((503, {}), politica=politica, duracao_chamada=3)
    assert isinstance(r.desfecho, ApiIndisponivel)
    assert 1 < r.tentativas < 5
    assert relogio.agora < 10 + 3


@pytest.mark.parametrize("resposta, esperado", [
    ((422, {"error": "cotacao_recusada", "motivo": "Idade"}), CotacaoRecusada("Idade")),
    ((422, {"detail": [{"type": "int_parsing"}]}), PedidoRejeitado(422)),
    ((400, {"error": "payload_invalido"}), PedidoRejeitado(400)),
])
def test_erro_definitivo_nao_repete(resposta, esperado):
    r, _, _ = cotar(resposta)
    assert r.desfecho == esperado
    assert r.tentativas == 1


@pytest.mark.parametrize("cep", ["26703-384", "26703384", "26.703-384", "CEP 26703-384", " cep: 26703 384 "])
def test_normaliza_cep(cep):
    assert PedidoCotacao(plano_id="premium", idade=35, veiculo_ano=2008, cep=cep).cep == "26703-384"


@pytest.mark.parametrize("campo, valor", [
    ("cep", ""), ("cep", None), ("cep", "2670-384"), ("cep", "00310-100"), ("cep", "nao sei"),
    ("plano_id", "ouro"), ("idade", -1),
    ("data_inicio", dt.date.today() - dt.timedelta(days=1)),
])
def test_bloqueia_pedido_ruim_antes_da_api(campo, valor):
    with pytest.raises(ValidationError):
        PedidoCotacao(**(PEDIDO.model_dump() | {campo: valor}))
