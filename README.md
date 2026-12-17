# Agente de cotação da AutoSeguro

Agente que atende leads de seguro de veículo: conversa, qualifica, cota na API legada e decide entre resolver sozinho ou passar para uma pessoa. O enunciado original está em [DESAFIO.md](DESAFIO.md).

**Comece por aqui:** [exemplos/execucao-completa.txt](exemplos/execucao-completa.txt) é uma conversa real do início ao fim. A primeira cotação dela falhou três vezes (502, timeout e 500) e saiu na quarta, como mostra a [trilha de eventos](exemplos/execucao-completa.trace.jsonl).

Em [exemplos/minha-conversa.txt](exemplos/minha-conversa.txt) há 6 conversas digitadas à mão no terminal, com a API rodando no Docker. A [trilha](exemplos/minha-conversa.trace.jsonl) mostra:

| Conversa | Situação | Resultado |
|---|---|---|
| 1 | Lead de 17 anos | Encerra sem cotar |
| 2 | Carros de 1966 e 1998, depois um 2020 | Duas recusas pela tabela. Depois cota os 3 planos, superando um erro 500 e um timeout, com todas as cotações conferidas. No aceite, encaminha com as recusas anteriores |
| 3 | Só a saudação | Pede os dados |
| 4 | Condutor de 98 anos | Recusa pela tabela |
| 5 | Veículo ano 2029 | A API recusa após um 502 e um 500, e o caso vai para uma pessoa |
| 6 | "falar com humano" | Encaminha na hora |

## Como rodar

Você precisa do [uv](https://docs.astral.sh/uv/) e de uma chave da API da Claude.

```bash
cp .env.example .env        # preencha ANTHROPIC_API_KEY

# terminal 1: API de cotação (ou: docker compose up --build)
(cd quote-service && uv run uvicorn app.main:app --port 8000)

# terminal 2: chat
uv run autoseguro
uv run autoseguro --roteiro roteiros/1-caminho-feliz.txt
```

Webhook HTTP, com resposta síncrona:

```bash
uv run uvicorn autoseguro.servidor:criar_app --factory --port 8080
curl localhost:8080/mensagens -H 'content-type: application/json' \
  -d '{"conversa_id":"c1","mensagem_id":"m1","texto":"Gol 2018, 28 anos, cep 20040-002, plano essencial"}'
```

Testes, sem chave e sem API no ar: `uv run pytest`

Para gravar uma conversa e gerar a transcrição a partir da trilha, com os dados pessoais mascarados:

```bash
AUTOSEGURO_TRACE=exemplos/minha-conversa.trace.jsonl uv run autoseguro
uv run python scripts/trilha_para_texto.py exemplos/minha-conversa.trace.jsonl > exemplos/minha-conversa.txt
```

## Como funciona

O LLM conversa, extrai os dados e sinaliza a intenção do lead. O código guarda os dados, cota, escreve os preços e executa o handoff.

| Arquivo | Papel |
|---|---|
| [agente.py](src/autoseguro/agente.py) | Loop com o LLM, ferramentas e regras de handoff |
| [quote_client.py](src/autoseguro/quote_client.py) | Cliente da `/quote`: validação, timeout e retry |
| [regras.py](src/autoseguro/regras.py) | Regras da `/planos`: recusa antecipada e conferência das cotações |
| [textos.py](src/autoseguro/textos.py) | Proposta, mensagens fixas e trava de valores |
| [privacidade.py](src/autoseguro/privacidade.py) | Mascaramento de dados pessoais |
| [rastreio.py](src/autoseguro/rastreio.py) | Trilha de eventos em JSONL |
| [cli.py](src/autoseguro/cli.py), [servidor.py](src/autoseguro/servidor.py) | Terminal e webhook |

## Quando a `/quote` falha

| Resposta da API | Ação |
|---|---|
| 5xx, 429, timeout, erro de rede ou 200 malformado | Repete, com backoff e jitter |
| 422 `cotacao_recusada` | Não repete: é regra de negócio |
| 400 ou 422 de validação | Não repete: o pedido está errado. Encaminha |
| Tentativas ou prazo esgotados | Encaminha, avisa o lead e **não cita preço** |

São até 4 tentativas, com timeout de 4s e prazo de 20s por cotação. Com as taxas padrão (20% de falha e 10% de lentidão), cerca de 0,8% das cotações devem esgotar as tentativas. A chamada lenta é abandonada porque repetir costuma ser mais rápido que esperar os 8s. Repetir é seguro, pois a `/quote` só calcula.

### O preço nunca vem do LLM

- O código monta a proposta com os valores da API, incluindo franquia, carência e primeiro pagamento pro-rata.
- Se o LLM escrever um valor que a API não devolveu, ou qualquer porcentagem, a mensagem é trocada antes de chegar ao lead e o evento `valor_bloqueado` é registrado.
- O CEP é obrigatório, embora seja opcional na API. Sem ele, ou com um formato como `"CEP 26703-384"`, a API omite o agravo regional e devolve um preço menor, com status 200. Para um Corolla 2008 no Premium, são R$ 492,85 em vez de R$ 640,71.
- O CEP precisa constar nas mensagens do lead, para o modelo não inventar um.
- Corrigir um dado descarta as cotações anteriores.

### Conferência pela tabela `/planos`

O agente lê as regras da `/planos` e refaz a conta da API: faixa etária, idade do veículo, agravo por prefixo de CEP, carência e pro-rata. A tabela é lida ao vivo, sem valores fixos no código. Essa conta **não gera preço para o lead**; ela serve para:

- **Recusar antes da API:** condutor acima de 75 anos ou veículo com mais de 20 anos é recusado assim que o dado é registrado, mesmo com a API fora do ar.
- **Conferir cada cotação:** mensalidade, franquia, coberturas, carência e primeiro pagamento precisam bater com a tabela. Se algo divergir, o preço não é mostrado e a conversa vai para uma pessoa (`cotacao_divergente`).
- **Informar a data da carência:** com data de início, a proposta diz quando roubo e furto passam a valer. A data é calculada pelo código, não pelo LLM.
- **Validar o CEP:** além dos 8 dígitos, recusa prefixo `00`, que não existe no Brasil.

Um teste compara essa conta com a lógica real da API em 1.000 perfis aleatórios.

## Quando passa para uma pessoa

| Motivo | Critério | Quem detecta |
|---|---|---|
| `pediu_humano` | O lead pede uma pessoa | LLM |
| `aceitou_proposta` | O lead aceita um plano **já cotado**. A API não emite apólice | LLM, e o código confere a cotação |
| `pediu_desconto` | O lead pede desconto ou negociação | LLM |
| `fora_do_escopo` | Sinistro, apólice existente, outro tipo de seguro | LLM |
| `api_indisponivel` | Tentativas ou prazo esgotados | Código |
| `pedido_rejeitado` | A API não aceitou o payload | Código |
| `cotacao_divergente` | A cotação da API não bate com a tabela `/planos` | Código |
| `recusa_ambigua` | Recusa sem regra explícita na tabela, como carro de ano-modelo seguinte | Código |
| `dados_insuficientes` | 4 turnos seguidos sem dado novo, antes da primeira cotação | Código |
| `midia_nao_processada` | 2 mídias seguidas | Código |
| `falha_llm` | Erro, recusa ou resposta inutilizável do modelo | Código |

**Recusas previstas na tabela** (mais de 75 anos, veículo com mais de 20) não vão para uma pessoa, que também não poderia aprová-las. O agente as detecta pela tabela, sem chamar a API, explica o motivo e aceita cotar outro perfil. Pelas faixas do gerador do dataset, isso atinge cerca de 30% dos leads. Se a conversa for encaminhada depois, o vendedor recebe as recusas anteriores, porque trocar de condutor após uma recusa pode ser legítimo ou não.

**Lead com menos de 18 anos:** o agente encerra a conversa sem cotar e pede que um adulto faça a cotação. A regra fica no código: basta o LLM registrar a idade. Os dados desse lead não são guardados, e mensagens seguintes ficam sem resposta automática.

O handoff leva motivo, resumo, dados e IDs das cotações. Depois dele, o agente se cala.

## Rastreabilidade

Cada linha de `traces/eventos.jsonl` tem `conversa_id`, `turno` e `evento`. Cada cotação tem um `cotacao_id`, presente em todas as tentativas, com resultado, status HTTP e duração. As chamadas ao LLM guardam `request_id`, tokens e duração.

```bash
grep conv_c92420da36e7 exemplos/execucao-completa.trace.jsonl | grep cotacao_tentativa
```

## Dados pessoais

- O agente não pede CPF, e-mail, telefone nem placa, porque a cotação não usa.
- Se o lead enviar, esses dados são mascarados **antes** de chegar ao LLM. O CEP passa, pois define o preço, mas no log fica só o prefixo.
- Nas mensagens de leads do dataset, nenhum CPF, e-mail, telefone ou placa no formato usado ali passou pela máscara.
- **Limite:** nomes próprios e endereços em texto livre não são detectados.

Os dados nos roteiros e exemplos são fictícios.

## Uso do dataset

Serviu para entender o fluxo dos atendimentos e para testar a máscara. **Não** usei as conversas como few-shot: os preços dos vendedores contradizem a API. Na `conv_00000`, o Premium sai por R$ 219,90, enquanto a API calcula R$ 640,71. Os vendedores também pedem CPF e não mencionam a carência.

## Outras decisões

- **Loop próprio na Messages API**, sem framework: o handoff e a trava de valores precisam interceptar cada passo, e o fluxo cabe em um arquivo.
- **`claude-opus-5-5` com esforço baixo**, adequado a chat. Para trocar, use `AUTOSEGURO_MODELO`.
- **Reenvio de webhook:** a mesma `mensagem_id` devolve a resposta original, sem cotar de novo.

## Limites e próximos passos

- As conversas ficam em memória: um processo só, perdidas ao reiniciar. O próximo passo seria um banco.
- O webhook não tem autenticação e não envia o handoff a um CRM; ele volta na resposta HTTP.
- A resposta é síncrona. Com a API instável, o lead pode esperar até cerca de 20s por cotação.
- Os 6 [roteiros](roteiros/) foram executados com o modelo real e conferidos manualmente. Falta uma avaliação automática com mais conversas.
- A idade do veículo é a diferença entre anos-calendário, como na API. Por isso, um carro 2006 é aceito até 31/12/2026 e recusado a partir de 01/01/2027.
- A tabela `/planos` é carregada uma vez por processo. Se ela mudar, o agente precisa ser reiniciado, ou passará a encaminhar as cotações como divergentes.
- A trava de valores usa expressões regulares e não pega valores por extenso, como "cento e cinquenta".

## Uso de IA

Desenvolvido com o Claude Code. As conversas estão em [ai-logs/](ai-logs/).
