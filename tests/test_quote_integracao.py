"""Cliente contra o quote-service real, em subprocesso e com a instabilidade controlada."""
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

import httpx

from autoseguro.quote_client import (
    ApiIndisponivel, Cotacao, CotacaoRecusada, PedidoCotacao, PoliticaRetry, QuoteClient,
)

SERVICO = Path(__file__).resolve().parent.parent / "quote-service"
RAPIDA = PoliticaRetry(timeout_s=0.5, espera_base_s=0.01)


@contextmanager
def api(**env):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        porta = s.getsockname()[1]
    url = f"http://127.0.0.1:{porta}"
    padrao = {"QUOTE_FAILURE_RATE": "0", "QUOTE_SLOW_RATE": "0"}
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(porta), "--log-level", "error"],
        cwd=SERVICO, env=os.environ | padrao | env,
    )
    try:
        for _ in range(100):
            try:
                httpx.get(f"{url}/health")
                break
            except httpx.TransportError:
                time.sleep(0.1)
        else:
            raise RuntimeError("quote-service nao subiu")
        yield url
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def pedido(**kw):
    return PedidoCotacao(**({"plano_id": "premium", "idade": 35, "veiculo_ano": 2022,
                             "cep": "CEP 26703-384"} | kw))


def test_cota_com_agravo_regional_e_repassa_recusa():
    with api() as url, QuoteClient(url) as c:
        cotacao = c.cotar(pedido()).desfecho
        assert isinstance(cotacao, Cotacao)
        assert cotacao.premio_mensal == Decimal("441.87")  # 339.90 * 1.30
        assert isinstance(c.cotar(pedido(idade=80)).desfecho, CotacaoRecusada)


def test_api_sempre_falhando_nao_gera_preco():
    with api(QUOTE_FAILURE_RATE="1") as url, QuoteClient(url, politica=RAPIDA) as c:
        r = c.cotar(pedido())
        assert isinstance(r.desfecho, ApiIndisponivel)
        assert r.tentativas == 4


def test_api_lenta_e_cortada_pelo_timeout():
    with api(QUOTE_SLOW_RATE="1", QUOTE_SLOW_SECONDS="2") as url, QuoteClient(url, politica=RAPIDA) as c:
        assert c.cotar(pedido()).desfecho == ApiIndisponivel("timeout")


def test_absorve_instabilidade_padrao():
    with api(QUOTE_FAILURE_RATE="0.2", QUOTE_SEED="42") as url, QuoteClient(url, politica=RAPIDA) as c:
        resultados = [c.cotar(pedido()) for _ in range(30)]
        assert all(isinstance(r.desfecho, Cotacao) for r in resultados)
        assert any(r.tentativas > 1 for r in resultados)
