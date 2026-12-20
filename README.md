# Esteira de acessos da Nimbus

API em Python com Google ADK 2 (`google-adk==2.2.0`): um pedido do RH em texto livre vira exatamente os acessos previstos em `dados/politica.json`, criados uma única vez nos quatro sistemas, com aprovação do gestor para o que é sensível e uma trilha de auditoria por pedido.

Resumo: **o modelo lê o pedido, a política decide o acesso e o código garante que ele aconteça uma vez só.** O único passo com LLM é o agente `extrator`. A conferência no diretório (via MCP), o cálculo dos acessos, o e-mail, a idempotência, o paralelismo, a aprovação e a trilha ficam todos em código determinístico.

| Arquivo | Papel |
| --- | --- |
| [`esteira/agente.py`](esteira/agente.py) | Agente `extrator` (`LlmAgent` com `output_schema`) |
| [`esteira/workflow.py`](esteira/workflow.py) | Grafo do workflow e todos os nós de código |
| [`esteira/politica.py`](esteira/politica.py) | Política aplicada em código e regra do e-mail |
| [`esteira/sistemas.py`](esteira/sistemas.py) | Clientes dos quatro sistemas, idempotentes, com retentativa |
| [`esteira/diretorio.py`](esteira/diretorio.py) | Cliente MCP do diretório da empresa |
| [`esteira/trilha.py`](esteira/trilha.py) | Trilha de auditoria (SQLite) e `TrilhaPlugin` do Runner |
| [`esteira/api.py`](esteira/api.py) | API FastAPI no contrato, `Runner` + `App` + sessões em SQLite |

## Arquitetura

### O grafo do workflow

Definido em [`esteira/workflow.py#L225-L244`](esteira/workflow.py#L225-L244):

```
START ─► preparar ─► extrator (LLM) ─► validar

validar ─"perguntar"──►  perguntar (RequestInput ao RH) ─► preparar            (laço)
validar ─"repetir"────►  preparar                                              (saída vazia do modelo)
validar ─"admissao"───►  aplicar_politica ─► ┬ criar_email  ┬─► juncao_admissao ─► concluir
                                             ├ criar_github ┤
                                             ├ criar_chat   ┤
                                             ├ criar_nuvem  ┤
                                             └ aprovacao    ┘   (RequestInput ao gestor)
validar ─"desligamento"► ┬ revogar_email  ┬─► juncao_desligamento ─► concluir
                         ├ revogar_github ┤
                         ├ revogar_chat   ┤
                         └ revogar_nuvem  ┘
```

| Nó | Tipo | O que faz e por quê |
| --- | --- | --- |
| `preparar` | código | Consulta `listar_times` e `listar_cargos` no MCP e monta a entrada do agente: o texto do RH, as perguntas e respostas anteriores e os ids válidos do diretório. Com as opções válidas na entrada, o modelo não precisa adivinhar ids e não precisa chamar ferramentas, o que evita a resposta vazia depois de uma chamada de ferramenta, comum em modelos menores. |
| `extrator` | **agente** `LlmAgent` ([`agente.py#L37-L42`](esteira/agente.py#L37-L42)) | Transforma o texto em `PedidoExtraido` (`tipo`, `pessoa`, `time`, `cargo`, `nivel`), via `output_schema`. Não tem ferramentas e o schema não tem campo de acesso, então ele não tem como escolher acesso. Roda como nó `single_turn`: vê só a entrada montada por `preparar`. O modelo vem de `ESTEIRA_MODELO` e as chamadas usam `HttpRetryOptions` contra erros 429/503 transitórios. |
| `validar` | código ([`#L54-L112`](esteira/workflow.py#L54-L112)) | Confere o que o agente extraiu no diretório, **sempre pelo MCP**: `consultar_time` (que também traz o gestor), `listar_cargos` (cargos e níveis) e, no desligamento, `consultar_colaborador` (pessoa ativa e e-mail). Faltou dado ou o dado não existe? Roteia para `perguntar`, sem inventar valor e antes de qualquer escrita. Se o modelo devolveu saída vazia, roteia `repetir` (até 2 vezes). Se está tudo certo, grava o pedido estruturado na trilha e roteia por `tipo`. |
| `perguntar` | código + `RequestInput` ([`#L115-L125`](esteira/workflow.py#L115-L125)) | Pausa o workflow com uma pendência `dado_faltante`. Na retomada, guarda a pergunta e a resposta em `conversa` e volta para `preparar`. É um laço condicional no grafo: resposta inválida (ex.: "time Jurídico") gera nova pergunta. |
| `aplicar_politica` | código ([`#L128-L137`](esteira/workflow.py#L128-L137)) | Calcula os acessos a partir de `dados/politica.json` e separa os sensíveis (Garantia 1). |
| `criar_email`, `criar_github`, `criar_chat`, `criar_nuvem` | código `async` ([`#L140-L162`](esteira/workflow.py#L140-L162)) | Um ramo por sistema, todos disparados juntos pelo fan-out (Garantia 4). Cada um usa o cliente idempotente de `sistemas.py` (Garantia 3). |
| `aprovacao` | código + `RequestInput` ([`#L164-L191`](esteira/workflow.py#L164-L191)) | Ramo irmão dos quatro sistemas. Sem sensíveis, conclui na hora e não abre pendência. Com sensíveis, abre a pendência `aprovacao` com o gestor do time e a lista dos acessos; na retomada, cria os sensíveis só se `aprovado` for `true` (Garantia 2). |
| `revogar_*` | código `async` ([`#L194-L216`](esteira/workflow.py#L194-L216)) | Desligamento: um ramo por sistema, em paralelo (Garantia 5). |
| `juncao_admissao`, `juncao_desligamento` | `JoinNode` | Só disparam quando **todos** os ramos do fan-out terminaram. |
| `concluir` | código | Marca `situacao = concluido` e registra na trilha. |

**API e execução** ([`esteira/api.py`](esteira/api.py)): `App(root_agent=workflow, plugins=[TrilhaPlugin()])` + `Runner` + `SqliteSessionService` (`var/sessoes.db`). Cada pedido é uma sessão do ADK. `POST /pedidos` cria a sessão e roda o workflow até ele concluir ou pausar. `POST /pedidos/{id}/respostas` retoma a pausa com um `FunctionResponse` cujo `id` é o da pendência (`pendencia.id` = id da interrupção do `RequestInput`). As três rotas montam o mesmo objeto (`_visao`) a partir do estado da sessão e das pausas ainda sem resposta.

### Limitações do framework e como contornei

- **A pausa só segura o próprio ramo.** `RequestInput` pausa apenas o nó que o emite, e os ramos irmãos seguem até o fim. Por isso a aprovação é um **ramo irmão** dos quatro sistemas, e não um passo antes deles: os não sensíveis são criados enquanto o gestor não responde, e `run_async` só devolve depois que os irmãos terminaram.
- **Responder fora do `adk web`.** Pelo código-fonte do ADK, a resposta é uma mensagem com `FunctionResponse(id=<interrupt_id>, name="adk_request_input", response=...)`, e as pausas pendentes são as `function_call` `adk_request_input` da sessão que ainda não têm `function_response` ([`api.py#L48-L56`](esteira/api.py#L48-L56), [`#L104-L118`](esteira/api.py#L104-L118)).
- **Resposta repetida.** O ADK aceita uma segunda resposta ao mesmo id sem erro e sem fazer nada. O `409` é decidido pela API **antes** de chamar o Runner, sob um `asyncio.Lock`, então a segunda resposta nunca chega ao workflow.
- **A saída do agente não chega ao plugin.** O Runner limpa `event.output` do agente antes do `on_event_callback`. O pedido estruturado é gravado na trilha pelo nó de código `validar`, que recebe a saída do agente como `node_input`. O plugin registra as perguntas abertas, a resposta bruta do modelo e erros de nó.
- **Nó síncrono bloqueia o paralelo.** Os nós de I/O são `async` e usam `httpx.AsyncClient`. Um erro não tratado num nó encerra o workflow inteiro, por isso a retentativa fica dentro do cliente de cada sistema, e não na repetição do nó.

## Garantias

### Garantia 1: quem decide acesso é a política

- [`esteira/politica.py#L17-L34`](esteira/politica.py#L17-L34) `acessos_da_politica(time, nivel)`: soma `todos` + `por_time[time]` + `por_nivel[nivel]`, lidos de `dados/politica.json`, e separa os itens marcados em `sensiveis`.
- [`esteira/workflow.py#L128-L137`](esteira/workflow.py#L128-L137) nó `aplicar_politica`: o plano de acessos (`plano` e `sensiveis` no estado) sai daí, e os ramos de provisionamento só leem esse plano.
- [`esteira/agente.py#L15-L20`](esteira/agente.py#L15-L20) `PedidoExtraido`: o schema do agente não tem campo de acesso.

**Por que não depende do modelo:** o modelo só devolve `time` e `nivel`, que `validar` confere no diretório pelo MCP. Valor fora do diretório vira pergunta ao RH, nunca acesso. A lista de acessos é uma função pura desses dois ids e do JSON da política. O código da solução não importa nada de `nimbus/` e não lê `dados/diretorio.json` (o diretório é consultado só em [`esteira/diretorio.py`](esteira/diretorio.py), por MCP).

### Garantia 2: nada sensível sem o gestor

- [`esteira/workflow.py#L164-L191`](esteira/workflow.py#L164-L191) nó `aprovacao`: sem resposta, `yield RequestInput(...)` com `payload` = `tipo: aprovacao`, `gestor` (vindo de `consultar_time` no MCP) e `acessos_sensiveis`. Na retomada, só chama `criar_github`/`criar_nuvem` para os sensíveis se `resposta["aprovado"] is True`. Na recusa, conclui sem eles e sem erro.
- O nó é um ramo irmão no fan-out ([`#L227`](esteira/workflow.py#L227)): os não sensíveis são criados enquanto a decisão não chega.
- Reinício: a sessão (com a pausa) fica em SQLite ([`api.py#L24-L26`](esteira/api.py#L24-L26)). Depois de reiniciar a API, a resposta retoma o workflow do ponto da pausa, sem repetir os ramos já concluídos.
- [`esteira/api.py#L104-L118`](esteira/api.py#L104-L118): `409` para pendência inexistente ou já respondida; numa aprovação, só `{"aprovado": true|false}` é aceito.

**Por que não depende do modelo:** a lista de sensíveis vem da política, o gestor vem do diretório e a decisão vem de um booleano enviado pela API. O modelo não participa de nenhum desses passos.

### Garantia 3: cada acesso acontece uma vez só

- [`esteira/sistemas.py#L52-L66`](esteira/sistemas.py#L52-L66) `_garantir`: antes de **cada** tentativa de escrita, lê o estado do sistema e só escreve se o efeito ainda não existe. Depois de uma falha (5xx ou erro de rede), espera com backoff (0,5 s a 4 s, até 20 tentativas) e **relê antes de escrever de novo**. `409` (conta já existe) e `404` (já removido) contam como sucesso.
- Nuvem, sem chave de idempotência ([`#L128-L139`](esteira/sistemas.py#L128-L139)): quando o sistema grava e responde `504`, a releitura (`GET /nuvem/papeis?email=`) encontra o papel e o `POST` não é repetido. Não há efeito `duplicado`, nem durante o processo.
- Chat ([`#L113-L125`](esteira/sistemas.py#L113-L125)): além da releitura, cada canal usa uma `Idempotency-Key` determinística (`<pedido>:<canal>:<email>`), a mesma em todas as tentativas.
- Timeout HTTP de 30 s: a esteira não desiste de uma chamada lenta que ainda vai gravar.

**Por que não depende do modelo:** a idempotência é do cliente HTTP, chamado por nós de código, sobre o plano que a política calculou.

### Garantia 4: os quatro sistemas em paralelo

- [`esteira/workflow.py#L225-L244`](esteira/workflow.py#L225-L244): `(aplicar_politica, ramos_admissao, juncao_admissao, concluir)` é um fan-out de cinco nós (quatro sistemas + aprovação). O ADK agenda cada um como uma tarefa asyncio, e o `JoinNode` só libera `concluir` quando todos terminam.
- Os nós de sistema são `async` ([`#L140-L162`](esteira/workflow.py#L140-L162)) e usam `httpx.AsyncClient`. Dentro de um sistema as escritas são sequenciais; entre sistemas, os intervalos se sobrepõem no `GET /admin/registro`.

**Por que não depende do modelo:** a forma do grafo é fixa em código. O modelo não escolhe ramos.

### Garantia 5: desligamento não deixa sobra

- Roteamento: `validar` emite a rota `desligamento`, que leva ao fan-out `revogar_*` ([`workflow.py#L194-L216`](esteira/workflow.py#L194-L216)) e a `juncao_desligamento`.
- [`esteira/sistemas.py#L143-L203`](esteira/sistemas.py#L143-L203): GitHub e chat percorrem **todos** os times e canais que aparecem na política (`universo_da_politica`, [`politica.py#L37-L40`](esteira/politica.py#L37-L40)), incluindo os sensíveis. A nuvem remove todas as atribuições devolvidas por `GET /nuvem/papeis?email=<pessoa>`. O e-mail é apagado. Cada remoção passa pelo mesmo `_garantir`: com o sistema fora do ar, insiste até concluir.
- Só se mexe em recursos filtrados pelo e-mail da pessoa, que vem do diretório (`consultar_colaborador`, via MCP). Acesso de outra pessoa não é tocado.

**Por que não depende do modelo:** o modelo só identifica a pessoa. Quem ela é e qual o e-mail dela vêm do diretório, e o que é revogado vem do estado real dos sistemas.

### Trilha de auditoria

[`esteira/trilha.py`](esteira/trilha.py) grava em SQLite (`var/esteira.db`, que sobrevive ao reinício) e `GET /pedidos/{id}/trilha` devolve a lista em ordem (`horario`, `etapa`, `detalhe`):

- `pedido_recebido` e `resposta_recebida`: gravadas pela API.
- `pergunta_aberta`, `resposta_do_modelo` e `erro_no_workflow`: gravadas pelo `TrilhaPlugin`.
- `consulta_diretorio`: gravada pelo cliente MCP.
- `agente_extraiu`, `pedido_estruturado`, `politica_aplicada`, `decisao_do_gestor` e `pedido_concluido`: gravadas pelos nós.
- `chamada_sistema`: gravada pelo cliente HTTP, uma entrada por chamada, com o resultado.

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior e [uv](https://docs.astral.sh/uv/).
- Uma chave do Google AI Studio (https://aistudio.google.com/apikey).

### Variáveis do `.env`

```bash
cp .env.example .env   # e preencha GOOGLE_API_KEY
```

| Variável | Obrigatória | Padrão | Uso |
| --- | --- | --- | --- |
| `GOOGLE_API_KEY` | sim | — | Chave do Google AI Studio |
| `GOOGLE_GENAI_USE_VERTEXAI` | não | `FALSE` | Usa a API do AI Studio, não a Vertex |
| `ESTEIRA_MODELO` | não | `gemini-3.6-flash` | Modelo Gemini do agente `extrator` (ex.: `gemini-3.8-flash`, `gemini-3.5-flash-lite`). Confira os limites ativos do seu projeto no AI Studio. |
| `NIMBUS_SISTEMAS_URL` | não | `http://localhost:8100` | Sistemas simulados |
| `NIMBUS_DIRETORIO_URL` | não | `http://localhost:8765/mcp` | Diretório (MCP) |

O agente faz **uma chamada ao modelo por pedido e uma por resposta de RH a uma pendência `dado_faltante`**. O fluxo completo do avaliador fica em torno de 10 chamadas.

### Subir tudo (três terminais, na raiz do projeto)

```bash
uv sync
uv run nimbus-sistemas      # terminal 1: sistemas simulados em http://localhost:8100
uv run nimbus-diretorio     # terminal 2: diretório MCP em http://localhost:8765/mcp
uv run python -m esteira    # terminal 3: a API em http://localhost:8000
```

Para reiniciar a API, use Ctrl+C e rode `uv run python -m esteira` de novo. Sessões e trilha ficam em `var/` (ignorado pelo Git); apague `var/sessoes.db` e `var/esteira.db` para começar do zero.

### Exemplo

```bash
curl -s -X POST localhost:8100/admin/reset
curl -s -X POST localhost:8000/pedidos -H 'Content-Type: application/json' \
  -d '{"texto": "Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03."}'
curl -s -X POST localhost:8000/pedidos/<pedido_id>/respostas -H 'Content-Type: application/json' \
  -d '{"pendencia_id": "<id>", "resposta": {"aprovado": true}}'
curl -s localhost:8000/pedidos/<pedido_id>
curl -s localhost:8000/pedidos/<pedido_id>/trilha
uv run nimbus-verificar --pessoa carla.mendes@nimbus.dev --time risco --cargo engenheiro-de-software --nivel pleno
```
