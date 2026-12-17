"""Regras do agente com LLM roteirizado e API de cotacao simulada."""
import json
from decimal import Decimal
from types import SimpleNamespace as NS

import anthropic
import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient

from autoseguro.agente import Agente, Conversa
from autoseguro.quote_client import QuoteClient
from autoseguro.rastreio import Rastreio
from autoseguro.servidor import criar_app
from autoseguro.textos import valores_nao_autorizados

CATALOGO = {
    "planos": [{"id": "completo", "nome": "Completo", "base_mensal": 209.9, "franquia": 3000, "coberturas": ["roubo"]}],
    "regras": {"faixa_etaria": [{"idade_min": 76, "recusar": True, "motivo": "Idade acima do limite."}]},
}
COTACAO = {
    "plano_id": "completo", "plano_nome": "Completo", "premio_mensal": 272.87, "franquia": 3000,
    "coberturas": ["colisao", "roubo"], "carencia": {"coberturas": ["roubo"], "dias": 30}, "moeda": "BRL",
}
DADOS = ("registrar_dados", {"idade": 35, "veiculo_ano": 2022, "cep": "26703-384"})
COTAR = ("cotar", {"plano_id": "completo", "data_inicio": None})
MSG_DADOS = "tenho 35 anos, carro 2022, cep 26703-384, cpf 389.083.863-43"


def humano(motivo, plano=None):
    return "encaminhar_para_humano", {"motivo": motivo, "plano_aceito": plano, "resumo": "resumo"}


class LLM:
    """Cada passo e um texto final, uma lista de chamadas de ferramenta ou uma excecao."""

    def __init__(self, *passos):
        self.passos, self.pedidos, self.messages = list(passos), [], self

    def create(self, **kw):
        self.pedidos.append(kw | {"messages": list(kw["messages"])})
        passo = self.passos.pop(0)
        if isinstance(passo, Exception):
            raise passo
        if isinstance(passo, str):
            blocos, stop = [NS(type="text", text=passo)], "end_turn"
        else:
            blocos = [NS(type="tool_use", id=f"t{i}", name=n, input=a) for i, (n, a) in enumerate(passo)]
            stop = "tool_use"
        uso = NS(input_tokens=1, output_tokens=1, cache_read_input_tokens=0)
        return NS(content=blocos, stop_reason=stop, model="fake", _request_id="req", usage=uso)


def montar(*passos, quote=(200, COTACAO)):
    def api(req):
        status, corpo = (200, CATALOGO) if req.url.path == "/planos" else quote
        return httpx.Response(status, json=corpo)

    llm, rastreio = LLM(*passos), Rastreio()
    quotes = QuoteClient(transport=httpx.MockTransport(api), dormir=lambda _: None)
    return Agente(llm, quotes, rastreio), Conversa("conv_teste"), llm, rastreio


def test_caminho_feliz_cota_e_encaminha_no_aceite():
    ag, c, _, rastreio = montar([DADOS, COTAR], "Quer seguir?", [humano("aceitou_proposta", "completo")])
    r = ag.responder(c, MSG_DADOS)
    assert "R$ 272,87 por mês" in r.mensagens[0] and "30 dias" in r.mensagens[0]
    assert r.mensagens[1] == "Quer seguir?" and r.handoff is None

    r = ag.responder(c, "fechado!")
    assert r.handoff.motivo == "aceitou_proposta"
    cotacao = next(e for e in rastreio.eventos if e["evento"] == "cotacao")
    assert r.handoff.cotacoes[0]["cotacao_id"] == cotacao["cotacao_id"]
    assert ag.responder(c, "oi?").mensagens == []  # com humano, o agente se cala


def test_dados_pessoais_nao_chegam_ao_llm_nem_ao_log():
    ag, c, llm, rastreio = montar([DADOS, COTAR], "ok")
    ag.responder(c, MSG_DADOS)
    assert "389.083" not in str(llm.pedidos)
    log = json.dumps(rastreio.eventos)
    assert "389.083" not in log and "26703" not in log


@pytest.mark.parametrize("quote, motivo", [
    ((503, {}), "api_indisponivel"),
    ((400, {"error": "payload_invalido"}), "pedido_rejeitado"),
    ((422, {"error": "cotacao_recusada", "motivo": "Idade do veiculo fora das faixas aceitas."}), "recusa_ambigua"),
])
def test_falha_da_cotacao_encaminha_sem_preco(quote, motivo):
    ag, c, _, _ = montar([DADOS, COTAR], quote=quote)
    r = ag.responder(c, MSG_DADOS)
    assert r.handoff.motivo == motivo
    assert "R$" not in "".join(r.mensagens)


def test_recusa_prevista_encerra_sem_humano_e_permite_corrigir():
    ag, c, _, _ = montar([DADOS, COTAR], "Claro!", [humano("pediu_humano")],
                         quote=(422, {"error": "cotacao_recusada", "motivo": "Idade acima do limite."}))
    r = ag.responder(c, MSG_DADOS)
    assert r.handoff is None and "Idade acima do limite." in r.mensagens[0]
    assert ag.responder(c, "tenho outro carro").mensagens == ["Claro!"]
    (recusa,) = ag.responder(c, "quero uma pessoa").handoff.recusas
    assert recusa["motivo"] == "Idade acima do limite." and recusa["dados"]["idade"] == 35


def test_bloqueia_preco_inventado_e_avisa_o_modelo():
    ag, c, llm, rastreio = montar("Fica uns R$ 150,00", "Oi")
    assert "150" not in ag.responder(c, "quanto fica?").mensagens[0]
    assert any(e["evento"] == "valor_bloqueado" for e in rastreio.eventos)
    ag.responder(c, "ok")
    assert llm.pedidos[-1]["messages"][-1]["role"] == "system"


@pytest.mark.parametrize("texto, ok", [
    ("R$ 272,87 por mês", True), ("franquia de R$ 3.000", True), ("272,87", True), ("carro 2022, 30 dias", True),
    ("R$ 272", False), ("250 reais", False), ("sai por 199,90", False), ("10% de desconto", False), ("R$ 1.272,87", False),
])
def test_trava_de_valores(texto, ok):
    assert (not valores_nao_autorizados(texto, {Decimal("272.87"), Decimal("3000")})) is ok


def test_recusa_cep_que_o_lead_nao_escreveu():
    ag, c, llm, _ = montar([DADOS], "Qual o CEP?")
    ag.responder(c, "tenho 35 anos e carro 2022")
    assert c.dados == {}
    assert llm.pedidos[-1]["messages"][-1]["content"][0]["is_error"]


@pytest.mark.parametrize("idade", [0, 12, 14])
def test_menor_de_15_encerra_sem_cotar_nem_guardar_dados(idade):
    registro = ("registrar_dados", {"idade": idade, "veiculo_ano": 2022, "cep": "26703-384"})
    ag, c, llm, rastreio = montar([registro, COTAR])
    r = ag.responder(c, f"tenho {idade} anos, carro 2022, cep 26703-384")
    assert r.encerrada and r.handoff is None
    assert "maior de 18 anos" in r.mensagens[0] and len(r.mensagens) == 1
    assert c.dados == {} and not any(e["evento"] == "cotacao" for e in rastreio.eventos)
    chamadas = len(llm.pedidos)
    assert ag.responder(c, "sou o pai dele").mensagens == []
    assert len(llm.pedidos) == chamadas


def test_15_anos_segue_para_a_api():
    registro = ("registrar_dados", {"idade": 15, "veiculo_ano": 2022, "cep": "26703-384"})
    ag, c, _, _ = montar([registro, COTAR], quote=(422, {"error": "cotacao_recusada", "motivo": "Idade fora das faixas aceitas."}))
    r = ag.responder(c, "tenho 15 anos, carro 2022, cep 26703-384")
    assert not r.encerrada and r.handoff.motivo == "recusa_ambigua"


def test_aceite_sem_cotacao_nao_encaminha():
    ag, c, _, _ = montar([humano("aceitou_proposta", "completo")], "Antes preciso cotar.")
    assert ag.responder(c, "fechado").handoff is None


def test_mudar_dado_descarta_cotacao():
    ag, c, _, _ = montar([DADOS, COTAR], "ok",
                         [("registrar_dados", {"idade": 20, "veiculo_ano": None, "cep": None})], "anotado")
    ag.responder(c, MSG_DADOS)
    ag.responder(c, "na verdade tenho 20")
    assert c.cotacoes == {} and c.dados["idade"] == 20


def test_encaminha_apos_turnos_sem_avanco():
    ag, c, _, _ = montar(*["Qual sua idade?"] * 4)
    rs = [ag.responder(c, "hm") for _ in range(4)]
    assert [bool(r.handoff) for r in rs] == [False, False, False, True]
    assert rs[-1].handoff.motivo == "dados_insuficientes" and len(rs[-1].mensagens) == 1


def test_segunda_midia_seguida_encaminha():
    ag, c, _, _ = montar("Pode escrever?")
    assert ag.responder(c, "", "audio").handoff is None
    assert ag.responder(c, "", "image").handoff.motivo == "midia_nao_processada"


def test_llm_fora_encaminha():
    erro = anthropic.APIConnectionError(request=httpx2.Request("POST", "http://x"))
    ag, c, _, _ = montar(erro)
    assert ag.responder(c, "oi").handoff.motivo == "falha_llm"


def test_webhook_recusa_telefone_como_id():
    ag, *_ = montar()
    corpo = {"conversa_id": "5511987654321", "mensagem_id": "m1", "texto": "oi"}
    assert TestClient(criar_app(ag)).post("/mensagens", json=corpo).status_code == 422


def test_webhook_nao_reprocessa_mensagem_repetida():
    ag, _, llm, _ = montar("Olá!")
    http = TestClient(criar_app(ag))
    corpo = {"conversa_id": "c1", "mensagem_id": "m1", "texto": "oi"}
    respostas = [http.post("/mensagens", json=corpo).json() for _ in range(2)]
    assert respostas == [{"mensagens": ["Olá!"], "handoff": None, "encerrada": False}] * 2
    assert len(llm.pedidos) == 1
