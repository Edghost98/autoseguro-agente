"""Agente de vendas.

Divisao de responsabilidade:
- O LLM conversa, extrai dados e sinaliza a intencao do lead, por ferramentas.
- O codigo guarda os dados, cota, escreve os precos e executa o handoff.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

import anthropic
from pydantic import ValidationError

from . import regras, textos
from .privacidade import mascarar_para_llm, mascarar_para_log
from .quote_client import (
    Catalogo, Cotacao, CotacaoRecusada, PedidoCotacao, PedidoRejeitado, QuoteClient,
)
from .rastreio import Rastreio

MODELO_PADRAO = "claude-opus-5-5"
MAX_CHAMADAS_LLM = 6        # por turno; evita loop de ferramentas
MAX_TURNOS_SEM_AVANCO = 4   # turnos seguidos sem dado novo, antes da primeira cotacao
MAX_MIDIAS_SEGUIDAS = 2
IDADE_MINIMA_PARA_ATENDER = 18  # abaixo disso o agente encerra sem cotar

Tipo = Literal["text", "audio", "image", "document"]

PROMPT = """Você é o assistente virtual da AutoSeguro e atende leads de seguro de veículo pelo WhatsApp, em português do Brasil. Seu objetivo é qualificar o lead, cotar e responder dúvidas sobre os planos. Hoje é {hoje}.

Para cotar você precisa da idade do condutor, do ano do veículo, do CEP onde ele dorme e do plano. Pergunte também quando o lead quer que o seguro comece, porque isso muda o primeiro pagamento; se ele não souber, cote sem a data. CPF, e-mail, telefone, placa e documentos não são necessários: não peça. Trechos como [CPF] são dados que o sistema ocultou.

Como trabalhar:
- Assim que o lead informar algum dado, use registrar_dados, inclusive para corrigir um dado anterior. Registre só o que ele disse, sem supor nada. Registre a idade mesmo que pareça baixa: o sistema decide o que fazer.
- Com idade, ano e CEP registrados, use cotar. Se o lead não escolheu plano, recomende um pela necessidade dele ou cote mais de um para comparar.
- O sistema envia ao lead a proposta completa, com preço, franquia e carência. Depois dela, escreva apenas uma frase curta convidando para o próximo passo, ou responda o que ficou pendente.
- Só fale de preços que o sistema já cotou nesta conversa. Não estime valores, não prometa desconto, não use porcentagens e não repita preços de concorrentes.
- Use encaminhar_para_humano quando o lead pedir uma pessoa, aceitar uma proposta, pedir desconto ou negociação, ou precisar de algo que você não pode resolver, como sinistro, apólice existente ou outro tipo de seguro. Uma objeção como "achei caro" ainda não é pedido de desconto: ofereça comparar com outro plano.
- Se não souber uma informação, diga isso. Não invente coberturas nem condições.

Estilo: mensagens curtas e cordiais, como no WhatsApp, com uma ou duas perguntas por vez. Para negrito, use *um asterisco* de cada lado, nunca dois. Se perguntarem, diga que é um assistente virtual.

{planos}"""

_NULO = {"type": "null"}
FERRAMENTAS: list[dict[str, Any]] = [
    {
        "name": "registrar_dados",
        "description": "Guarda dados que o lead informou. Use null no que ele não informou nesta mensagem. Alterar um dado descarta as cotações anteriores.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "idade": {"anyOf": [{"type": "integer"}, _NULO], "description": "Idade do condutor, em anos"},
                "veiculo_ano": {"anyOf": [{"type": "integer"}, _NULO], "description": "Ano do veículo, com 4 dígitos"},
                "cep": {"anyOf": [{"type": "string"}, _NULO], "description": "CEP exatamente como o lead escreveu"},
            },
            "required": ["idade", "veiculo_ano", "cep"],
            "additionalProperties": False,
        },
    },
    {
        "name": "cotar",
        "description": "Cota um plano com os dados já registrados e envia a proposta ao lead. Chame uma vez por plano.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "plano_id": {"type": "string", "enum": ["essencial", "completo", "premium"]},
                "data_inicio": {"anyOf": [{"type": "string"}, _NULO], "description": "Início desejado, AAAA-MM-DD"},
            },
            "required": ["plano_id", "data_inicio"],
            "additionalProperties": False,
        },
    },
    {
        "name": "encaminhar_para_humano",
        "description": "Passa a conversa para uma pessoa do time e encerra o atendimento automático. O sistema avisa o lead.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {
                "motivo": {"type": "string", "enum": ["pediu_humano", "aceitou_proposta", "pediu_desconto", "fora_do_escopo"]},
                "plano_aceito": {"anyOf": [{"type": "string", "enum": ["essencial", "completo", "premium"]}, _NULO]},
                "resumo": {"type": "string", "description": "Uma ou duas frases para o vendedor, sem dados pessoais"},
            },
            "required": ["motivo", "plano_aceito", "resumo"],
            "additionalProperties": False,
        },
    },
]


@dataclass(frozen=True)
class Handoff:
    motivo: str
    resumo: str
    dados: dict[str, Any]
    cotacoes: list[dict[str, Any]]
    # Recusas anteriores com os dados usados: trocar de condutor depois de uma recusa por idade
    # pode ser legitimo ou nao, e quem avalia e o vendedor.
    recusas: list[dict[str, Any]]


@dataclass
class Conversa:
    id: str
    inicio: dt.date = field(default_factory=dt.date.today)
    historico: list[dict[str, Any]] = field(default_factory=list)
    sistema: str | None = None
    dados: dict[str, Any] = field(default_factory=dict)
    cotacoes: dict[str, tuple[str, Cotacao]] = field(default_factory=dict)  # plano -> (id, cotacao)
    recusas: list[dict[str, Any]] = field(default_factory=list)
    digitos_do_lead: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)
    turno: int = 0
    sem_avanco: int = 0
    midias_seguidas: int = 0
    handoff: Handoff | None = None
    encerrada: str | None = None  # motivo, quando o agente encerra sem passar para uma pessoa


@dataclass(frozen=True)
class Resposta:
    mensagens: list[str]
    handoff: Handoff | None
    encerrada: bool = False


class _FimDoTurno(Exception):
    """Uma ferramenta ja disse ao lead tudo que havia para dizer."""


class Agente:
    def __init__(self, llm: Any, quotes: QuoteClient, rastreio: Rastreio, modelo: str = MODELO_PADRAO):
        self._llm = llm
        self._quotes = quotes
        self._rastreio = rastreio
        self._modelo = modelo
        self._catalogo: Catalogo | None = None

    # --- entrada -----------------------------------------------------------------

    def responder(self, c: Conversa, texto: str, tipo: Tipo = "text") -> Resposta:
        c.turno += 1
        self._log(c, "mensagem_lead", tipo=tipo, texto=texto)
        if c.handoff or c.encerrada:
            self._log(c, "ignorada_com_humano" if c.handoff else "ignorada_encerrada")
            return Resposta([], c.handoff, bool(c.encerrada))

        saida: list[str] = []
        c.midias_seguidas = 0 if tipo == "text" else c.midias_seguidas + 1
        if c.midias_seguidas >= MAX_MIDIAS_SEGUIDAS:
            self._encaminhar(c, saida, "midia_nao_processada", "O lead enviou mídias que o agente não abre.")
        else:
            antes = dict(c.dados)
            self._conversar(c, texto, tipo, saida)
            avancou = c.dados != antes or c.cotacoes
            c.sem_avanco = 0 if avancou else c.sem_avanco + 1
            if not (c.handoff or c.encerrada) and c.sem_avanco >= MAX_TURNOS_SEM_AVANCO:
                saida.clear()
                self._encaminhar(c, saida, "dados_insuficientes", "O agente não obteve os dados para cotar.")

        for m in saida:
            self._log(c, "mensagem_agente", texto=m)
        return Resposta(saida, c.handoff, bool(c.encerrada))

    # --- loop com o LLM ----------------------------------------------------------

    def _conversar(self, c: Conversa, texto: str, tipo: Tipo, saida: list[str]) -> None:
        if self._catalogo is None:
            self._catalogo = self._quotes.catalogo()
        if c.sistema is None:  # fixo durante a conversa, para preservar o cache
            c.sistema = PROMPT.format(hoje=f"{c.inicio:%d/%m/%Y}", planos=_descrever(self._catalogo))

        if tipo == "text":
            c.digitos_do_lead.append(re.sub(r"(?<=\d)[\s.-]+(?=\d)", "", texto))
            conteudo = mascarar_para_llm(texto)
        else:
            conteudo = f"[O lead enviou um arquivo do tipo {tipo}, que você não consegue abrir. Peça a informação por texto.]"
        c.historico.append({"role": "user", "content": conteudo})
        if c.avisos:
            c.historico.append({"role": "system", "content": "\n".join(c.avisos)})
            c.avisos = []

        for _ in range(MAX_CHAMADAS_LLM):
            r = self._chamar_llm(c)
            if r is None or r.stop_reason not in ("end_turn", "tool_use"):
                break
            c.historico.append({"role": "assistant", "content": r.content})

            if r.stop_reason == "end_turn":
                final = "\n".join(b.text for b in r.content if b.type == "text").strip()
                if final:
                    saida.append(self._conferir_valores(c, final))
                if saida:
                    return
                break

            resultados, fim = [], False
            for b in r.content:
                if b.type != "tool_use":
                    continue
                if fim:
                    conteudo, erro = "Não executada: o turno já terminou.", True
                else:
                    try:
                        conteudo, erro = self._executar(c, b.name, b.input, saida)
                    except _FimDoTurno as e:
                        conteudo, erro, fim = str(e), False, True
                resultados.append({"type": "tool_result", "tool_use_id": b.id, "content": conteudo, "is_error": erro})
            c.historico.append({"role": "user", "content": resultados})
            if fim:
                return

        # Falha do provedor, recusa, corte por tamanho, resposta vazia ou loop sem fim.
        self._encaminhar(c, saida, "falha_llm", "O modelo não respondeu de forma utilizável.")

    def _chamar_llm(self, c: Conversa) -> Any | None:
        inicio = time.monotonic()
        try:
            r = self._llm.messages.create(
                model=self._modelo,
                max_tokens=4000,
                system=c.sistema,
                tools=FERRAMENTAS,
                messages=c.historico,
                output_config={"effort": "low"},
                cache_control={"type": "ephemeral"},
            )
        except anthropic.APIError as e:  # o SDK ja repetiu o que valia a pena
            self._log(c, "llm", resultado="erro", erro=type(e).__name__,
                      status=getattr(e, "status_code", None), duracao_ms=_ms(inicio))
            return None
        self._log(
            c, "llm", resultado=r.stop_reason, modelo=r.model, request_id=r._request_id,
            duracao_ms=_ms(inicio), tokens_entrada=r.usage.input_tokens,
            tokens_cache=r.usage.cache_read_input_tokens, tokens_saida=r.usage.output_tokens,
        )
        return r

    def _conferir_valores(self, c: Conversa, texto: str) -> str:
        permitidos = textos.autorizados([q for _, q in c.cotacoes.values()], self._catalogo)
        ruins = textos.valores_nao_autorizados(texto, permitidos)
        if not ruins:
            return texto
        self._log(c, "valor_bloqueado", valores=ruins)
        troca = (
            "Os valores que valem são os da proposta acima. Quer comparar com outro plano ou tirar alguma dúvida?"
            if c.cotacoes else
            "Para te passar um valor, preciso calcular no sistema. Me conta sua idade, o ano do carro e o CEP onde ele dorme?"
        )
        c.avisos.append(
            f"Sua mensagem anterior citou valores que o sistema não cotou e não foi enviada. O lead recebeu: {troca}"
        )
        return troca

    # --- ferramentas -------------------------------------------------------------

    def _executar(self, c: Conversa, nome: str, args: dict[str, Any], saida: list[str]) -> tuple[str, bool]:
        """Devolve (conteudo, e_erro)."""
        match nome:
            case "registrar_dados":
                return self._registrar(c, args, saida)
            case "cotar":
                return self._cotar(c, args, saida)
            case "encaminhar_para_humano":
                plano = args["plano_aceito"]
                if args["motivo"] == "aceitou_proposta" and plano not in c.cotacoes:
                    return "Não há cotação válida desse plano. Cote antes e confirme com o lead.", True
                resumo = args["resumo"] + (f" Plano aceito: {plano}." if plano else "")
                self._encaminhar(c, saida, args["motivo"], resumo)
                raise _FimDoTurno("Encaminhado.")
        return f"Ferramenta desconhecida: {nome}", True

    def _registrar(self, c: Conversa, args: dict[str, Any], saida: list[str]) -> tuple[str, bool]:
        novos = {k: v for k, v in args.items() if v is not None}
        # Valida cada campo com as regras do pedido, completando o resto com valores neutros.
        neutro = {"plano_id": "essencial", "idade": 30, "veiculo_ano": 2020, "cep": "01310-100"}
        try:
            pedido = PedidoCotacao(**(neutro | novos))
        except ValidationError as e:
            return "Nada foi registrado. " + _erros(e), True
        if novos.get("idade", IDADE_MINIMA_PARA_ATENDER) < IDADE_MINIMA_PARA_ATENDER:
            # Nao guarda os dados de um menor: so o motivo do encerramento.
            c.encerrada = "menor_de_18"
            saida.append(textos.ENCERRAMENTO["menor_de_18"])
            self._log(c, "conversa_encerrada", motivo=c.encerrada)
            raise _FimDoTurno(f"Conversa encerrada. O lead recebeu: {textos.ENCERRAMENTO['menor_de_18']}")
        if "cep" in novos:
            novos["cep"] = pedido.cep
            # O CEP define o agravo regional: precisa ter sido escrito pelo lead.
            if not any(pedido.cep.replace("-", "") in d for d in c.digitos_do_lead):
                return "Nada foi registrado. Esse CEP não aparece nas mensagens do lead. Peça o CEP completo.", True

        if any(c.dados.get(k) != v for k, v in novos.items()):
            c.dados |= novos
            c.cotacoes.clear()
            self._log(c, "dados_registrados", dados=c.dados)
        # Recusa da tabela sai ja no registro, sem esperar os outros dados nem a API.
        if self._catalogo and (motivo := regras.recusa_prevista(
                self._catalogo, c.dados.get("idade"), c.dados.get("veiculo_ano"), dt.date.today())):
            self._recusar(c, saida, motivo, cotacao_id=None)
        faltam = self._faltam(c)
        return (f"Registrado. Ainda faltam: {', '.join(faltam)}." if faltam else "Registrado. Já é possível cotar."), False

    @staticmethod
    def _faltam(c: Conversa) -> list[str]:
        return [k for k in ("idade", "veiculo_ano", "cep") if k not in c.dados]

    def _cotar(self, c: Conversa, args: dict[str, Any], saida: list[str]) -> tuple[str, bool]:
        if faltam := self._faltam(c):
            return f"Não cotado. Faltam: {', '.join(faltam)}.", True
        try:
            pedido = PedidoCotacao(**c.dados, plano_id=args["plano_id"], data_inicio=args["data_inicio"])
        except ValidationError as e:
            return "Não cotado. " + _erros(e), True
        hoje = dt.date.today()
        if self._catalogo and (motivo := regras.recusa_prevista(self._catalogo, pedido.idade, pedido.veiculo_ano, hoje)):
            self._recusar(c, saida, motivo, cotacao_id=None)

        r = self._quotes.cotar(pedido, lambda t: self._log(c, "cotacao_tentativa", **asdict(t)))
        d = r.desfecho
        # Confere a cotacao com a tabela. Sem tabela (a /planos falhou), vale a API.
        divergentes = None
        if isinstance(d, Cotacao) and self._catalogo:
            divergentes = regras.divergencias(self._catalogo, pedido, d, hoje)
        self._log(
            c, "cotacao", cotacao_id=r.cotacao_id, resultado=type(d).__name__, tentativas=r.tentativas,
            pedido=pedido.model_dump(mode="json"),
            premio_mensal=str(d.premio_mensal) if isinstance(d, Cotacao) else None,
            motivo=d.motivo if isinstance(d, CotacaoRecusada) else None,
            conferencia=None if not isinstance(d, Cotacao) else (
                "sem_tabela" if divergentes is None else divergentes or "ok"),
        )

        if isinstance(d, Cotacao) and divergentes:
            self._encaminhar(c, saida, "cotacao_divergente",
                             "A cotação da API não bate com a tabela de planos: " + "; ".join(divergentes))
            raise _FimDoTurno("Encaminhado.")
        if isinstance(d, Cotacao):
            c.cotacoes[d.plano_id] = (r.cotacao_id, d)
            texto = textos.proposta(d, pedido.data_inicio)
            saida.append(texto)
            return f"Proposta enviada ao lead:\n{texto}", False

        if isinstance(d, CotacaoRecusada):
            # Recusa prevista na tabela encerra aqui; qualquer outra vai para uma pessoa.
            if self._catalogo and d.motivo in self._catalogo.motivos_de_recusa:
                self._recusar(c, saida, d.motivo, cotacao_id=r.cotacao_id)
            c.recusas.append({"cotacao_id": r.cotacao_id, "motivo": d.motivo, "dados": dict(c.dados)})
            self._encaminhar(c, saida, "recusa_ambigua", f"Cotação recusada pela API: {d.motivo}")
        elif isinstance(d, PedidoRejeitado):
            self._encaminhar(c, saida, "pedido_rejeitado", f"A API rejeitou o pedido (HTTP {d.status}).")
        else:
            self._encaminhar(c, saida, "api_indisponivel",
                             f"API de cotação fora após {r.tentativas} tentativas. Plano pedido: {pedido.plano_id}.")
        raise _FimDoTurno("Encaminhado.")

    def _recusar(self, c: Conversa, saida: list[str], motivo: str, cotacao_id: str | None) -> None:
        c.recusas.append({"cotacao_id": cotacao_id, "motivo": motivo, "dados": dict(c.dados)})
        texto = textos.recusa(motivo)
        saida.append(texto)
        self._log(c, "recusa", motivo=motivo, origem="api" if cotacao_id else "tabela")
        raise _FimDoTurno(f"Cotação recusada. O lead já recebeu: {texto}")

    # --- handoff e rastreio ------------------------------------------------------

    def _encaminhar(self, c: Conversa, saida: list[str], motivo: str, resumo: str) -> None:
        c.handoff = Handoff(
            motivo=motivo,
            resumo=mascarar_para_log(resumo),
            dados=mascarar_para_log(c.dados),
            cotacoes=[{"cotacao_id": i, "plano_id": q.plano_id, "premio_mensal": str(q.premio_mensal)}
                      for i, q in c.cotacoes.values()],
            recusas=mascarar_para_log(c.recusas),
        )
        saida.append(textos.HANDOFF[motivo])
        self._log(c, "handoff", **asdict(c.handoff))

    def _log(self, c: Conversa, evento: str, **dados: Any) -> None:
        self._rastreio.registrar(c.id, c.turno, evento, **dados)


def _descrever(catalogo: Catalogo | None) -> str:
    if catalogo is None:
        return "Os detalhes dos planos (essencial, completo e premium) estão indisponíveis agora: não descreva coberturas."
    linhas = [
        f"- {p.nome} ({p.id}): {', '.join(textos.COBERTURAS.get(x, x) for x in p.coberturas)}. Franquia {textos.brl(p.franquia)}."
        for p in catalogo.planos
    ]
    return "Planos disponíveis:\n" + "\n".join(linhas)


def _erros(e: ValidationError) -> str:
    return "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())


def _ms(inicio: float) -> int:
    return round((time.monotonic() - inicio) * 1000)
