"""Cliente da API legada de cotacao (`POST /quote`).

Garantia central: so existe preco quando a API devolveu um 200 bem formado. Qualquer
outro desfecho e um tipo diferente, sem campo de preco, e quem chama precisa trata-lo:

    Cotacao            -> preco valido
    CotacaoRecusada    -> regra de negocio (idade, veiculo); repetir nao muda nada
    PedidoRejeitado    -> a API nao aceitou o payload; provavel bug nosso
    ApiIndisponivel    -> tentativas ou prazo esgotados
"""
from __future__ import annotations

import datetime as dt
import random
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator


class PedidoCotacao(BaseModel):
    """Dados validados antes da chamada, porque a API aceita em silencio entradas ruins."""

    plano_id: Literal["essencial", "completo", "premium"]
    idade: int = Field(ge=0, le=200)
    veiculo_ano: int = Field(ge=1950, le=2100)
    # Opcional na API, obrigatorio aqui: sem CEP valido ela omite o agravo regional
    # e devolve um preco menor que o real, com status 200.
    cep: str
    data_inicio: dt.date | None = None

    @field_validator("cep")
    @classmethod
    def _normalizar_cep(cls, valor: str) -> str:
        digitos = re.sub(r"[\s.-]", "", re.sub(r"^\s*cep\b:?", "", valor, flags=re.I))
        if not re.fullmatch(r"[0-9]{8}", digitos):
            raise ValueError("CEP deve ter 8 digitos")
        if digitos.startswith("00"):
            raise ValueError("CEP inexistente: os CEPs do Brasil comecam em 01000-000")
        return f"{digitos[:5]}-{digitos[5:]}"

    @field_validator("data_inicio")
    @classmethod
    def _recusar_passado(cls, valor: dt.date | None) -> dt.date | None:
        if valor and valor < dt.date.today():
            raise ValueError("data_inicio nao pode estar no passado")
        return valor


class Carencia(BaseModel):
    coberturas: list[str]
    dias: int


class ProRata(BaseModel):
    dias_no_mes: int
    dias_cobrados: int
    valor_primeiro_pagamento: Decimal = Field(gt=0)


class Cotacao(BaseModel):
    plano_id: str
    plano_nome: str
    premio_mensal: Decimal = Field(gt=0)
    franquia: Decimal
    coberturas: list[str]
    carencia: Carencia
    moeda: Literal["BRL"]
    primeiro_pagamento_pro_rata: ProRata | None = None


class Plano(BaseModel):
    id: str
    nome: str
    # So para conferir a cotacao da API. Nao entra no prompt: nao e o preco do lead.
    base_mensal: Decimal
    franquia: Decimal
    coberturas: list[str]


class Catalogo(BaseModel):
    planos: list[Plano]
    regras: dict[str, Any]

    @property
    def motivos_de_recusa(self) -> set[str]:
        """Recusas previstas na tabela. Qualquer outro motivo e tratado como ambiguo."""
        faixas = self.regras.get("faixa_etaria", []) + self.regras.get("idade_veiculo", [])
        return {f["motivo"] for f in faixas if f.get("recusar") and f.get("motivo")}


@dataclass(frozen=True)
class CotacaoRecusada:
    motivo: str


@dataclass(frozen=True)
class PedidoRejeitado:
    status: int


@dataclass(frozen=True)
class ApiIndisponivel:
    ultimo_erro: str


Desfecho = Cotacao | CotacaoRecusada | PedidoRejeitado | ApiIndisponivel


@dataclass(frozen=True)
class Tentativa:
    """Registro para rastreio. Nao leva dados do lead nem o corpo da resposta."""

    cotacao_id: str
    numero: int
    resultado: str  # ok | recusada | rejeitada | http_503 | timeout | erro_rede | resposta_invalida
    status: int | None
    duracao_ms: int


@dataclass(frozen=True)
class ResultadoCotacao:
    cotacao_id: str
    tentativas: int
    desfecho: Desfecho


@dataclass(frozen=True)
class PoliticaRetry:
    """Com os padroes da API (20% de falha, 10% de lentidao de 8s), 4 tentativas deixam
    cerca de 0,8% das cotacoes sem resposta (0,3 ** 4). O timeout de 4s abandona a chamada
    lenta, pois repetir costuma ser mais rapido que esperar os 8s. `/quote` so calcula,
    nao grava nada, entao repetir e seguro.
    """

    max_tentativas: int = 4
    timeout_s: float = 4.0
    prazo_total_s: float = 20.0
    espera_base_s: float = 0.5


class QuoteClient:
    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        *,
        politica: PoliticaRetry = PoliticaRetry(),
        transport: httpx.BaseTransport | None = None,
        dormir: Callable[[float], None] = time.sleep,
        relogio: Callable[[], float] = time.monotonic,
    ):
        self._http = httpx.Client(base_url=base_url, transport=transport)
        self._politica = politica
        self._dormir = dormir
        self._relogio = relogio

    def __enter__(self) -> QuoteClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def catalogo(self) -> Catalogo | None:
        """Planos e motivos de recusa, ou None se a API nao responder."""
        for _ in range(3):
            try:
                r = self._http.get("/planos", timeout=self._politica.timeout_s)
                r.raise_for_status()
                return Catalogo.model_validate_json(r.content)
            except (httpx.HTTPError, ValidationError):
                self._dormir(self._politica.espera_base_s)
        return None

    def cotar(
        self, pedido: PedidoCotacao, ao_tentar: Callable[[Tentativa], None] = lambda _: None
    ) -> ResultadoCotacao:
        p = self._politica
        cotacao_id = f"cot_{uuid.uuid4().hex}"
        payload = pedido.model_dump(mode="json", exclude_none=True)
        fim = self._relogio() + p.prazo_total_s
        erro = "prazo_esgotado"
        feitas = 0

        while feitas < p.max_tentativas and (restante := fim - self._relogio()) > 0:
            feitas += 1
            inicio = self._relogio()
            desfecho, erro, status = self._tentar(payload, min(p.timeout_s, restante))
            duracao_ms = round((self._relogio() - inicio) * 1000)
            ao_tentar(Tentativa(cotacao_id, feitas, erro, status, duracao_ms))
            if desfecho is not None:
                return ResultadoCotacao(cotacao_id, feitas, desfecho)

            if feitas < p.max_tentativas:
                # Backoff exponencial com jitter, para nao sincronizar clientes
                espera = p.espera_base_s * 2 ** (feitas - 1) * random.uniform(0.5, 1.0)
                if self._relogio() + espera >= fim:
                    break
                self._dormir(espera)

        return ResultadoCotacao(cotacao_id, feitas, ApiIndisponivel(erro))

    def _tentar(self, payload: dict, timeout: float) -> tuple[Desfecho | None, str, int | None]:
        """Devolve (desfecho, resultado, status). Desfecho None significa "vale repetir"."""
        try:
            r = self._http.post("/quote", json=payload, timeout=timeout)
        except httpx.TimeoutException:
            return None, "timeout", None
        except httpx.RequestError:
            return None, "erro_rede", None

        if r.status_code == 200:
            try:
                cotacao = Cotacao.model_validate_json(r.content)
            except ValidationError:
                return None, "resposta_invalida", 200
            if cotacao.plano_id != payload["plano_id"]:
                return None, "resposta_invalida", 200
            return cotacao, "ok", 200

        if r.status_code >= 500 or r.status_code == 429:
            return None, f"http_{r.status_code}", r.status_code

        # O 422 tem dois significados: recusa de negocio ou validacao do FastAPI.
        if r.status_code == 422 and (motivo := _motivo_recusa(r)):
            return CotacaoRecusada(motivo), "recusada", 422
        return PedidoRejeitado(r.status_code), "rejeitada", r.status_code


def _motivo_recusa(r: httpx.Response) -> str | None:
    try:
        corpo = r.json()
    except ValueError:
        return None
    if isinstance(corpo, dict) and corpo.get("error") == "cotacao_recusada":
        return corpo.get("motivo") or "Motivo nao informado."
    return None
