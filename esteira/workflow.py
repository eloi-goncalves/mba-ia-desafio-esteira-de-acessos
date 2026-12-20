"""O workflow da esteira (grafo do Google ADK 2).

    START -> preparar -> extrator (LLM) -> validar
    validar --perguntar-->    perguntar (RequestInput ao RH) -> preparar   (laço)
    validar --repetir-->      preparar   (o modelo devolveu saída vazia)
    validar --admissao-->     aplicar_politica -> (criar_email, criar_github, criar_chat, criar_nuvem, aprovacao)
                              -> juncao_admissao -> concluir
    validar --desligamento--> (revogar_email, revogar_github, revogar_chat, revogar_nuvem)
                              -> juncao_desligamento -> concluir

Só o `extrator` usa o modelo; todos os outros nós são código determinístico.
"""

from typing import Any

from google.adk.agents.context import Context
from google.adk.events import Event, RequestInput
from google.adk.workflow import JoinNode, Workflow, node

from . import sistemas
from .agente import extrator
from .diretorio import consultar
from .politica import acessos_da_politica, email_corporativo, sem_acentos
from .trilha import registrar


def _casar(valor: str | None, opcoes: list) -> str | None:
    """Devolve o id da opção do diretório que corresponde ao valor (id ou nome)."""
    if not valor:
        return None
    alvo = sem_acentos(valor).replace(" ", "-")
    for opcao in opcoes:
        opcao_id, nome = (opcao["id"], opcao["nome"]) if isinstance(opcao, dict) else (opcao, opcao)
        if alvo in (sem_acentos(opcao_id), sem_acentos(nome).replace(" ", "-")):
            return opcao_id
    return None


@node
async def preparar(pedido_id: str, texto: str, conversa: list) -> str:
    """Monta a entrada do agente: o pedido, as respostas do RH e as opções válidas do diretório."""
    times = (await consultar(pedido_id, "listar_times"))["times"]
    cargos = await consultar(pedido_id, "listar_cargos")
    linhas = [f"Pedido do RH: {texto}"]
    for troca in conversa:
        linhas.append(f"Pergunta ao RH: {troca['pergunta']}")
        linhas.append(f"Resposta do RH: {troca['resposta']}")
    linhas.append("Times válidos (id: nome): " + "; ".join(f"{t['id']}: {t['nome']}" for t in times))
    linhas.append("Cargos válidos (id: nome): " + "; ".join(f"{c['id']}: {c['nome']}" for c in cargos["cargos"]))
    linhas.append("Níveis válidos: " + ", ".join(cargos["niveis"]))
    return "\n".join(linhas)


@node
async def validar(ctx: Context, node_input: Any, pedido_id: str):
    """Confere no diretório (via MCP) o que o agente extraiu. Nada é criado antes disso."""
    if node_input is None and ctx.state.get("tentativas_modelo", 0) < 2:
        ctx.state["tentativas_modelo"] = ctx.state.get("tentativas_modelo", 0) + 1
        yield Event(route="repetir")
        return
    extraido = dict(node_input or {})
    registrar(pedido_id, "agente_extraiu", extraido)

    tipo = sem_acentos(extraido.get("tipo") or "")
    pessoa = (extraido.get("pessoa") or "").strip()
    pedido = {"tipo": tipo or None, "pessoa": pessoa or None}
    faltas = []

    if tipo not in ("admissao", "desligamento"):
        faltas.append("O pedido é de admissão ou de desligamento?")
    if not pessoa:
        faltas.append("Qual é o nome completo da pessoa?")

    if tipo == "desligamento" and pessoa:
        colaborador = await consultar(pedido_id, "consultar_colaborador", nome_ou_email=pessoa)
        if colaborador.get("encontrado") and colaborador.get("situacao") == "ativo":
            ctx.state["email"] = colaborador["email"]
        else:
            faltas.append(f"Não encontrei {pessoa} entre os colaboradores ativos. Qual é o nome completo de quem sai?")

    if tipo == "admissao":
        pedido.update(time=None, cargo=None, nivel=None)
        quem = pessoa or "a pessoa"
        time = extraido.get("time")
        dados_time = await consultar(pedido_id, "consultar_time", nome_ou_id=time) if time else {}
        if dados_time.get("encontrado"):
            pedido["time"] = dados_time["id"]
            ctx.state["gestor"] = dados_time["gestor"]
        elif time:
            faltas.append(f"O time {time} não existe no diretório. Qual é o time de {quem}?")
        else:
            faltas.append(f"Qual é o time de {quem}?")

        diretorio = await consultar(pedido_id, "listar_cargos")
        pedido["cargo"] = _casar(extraido.get("cargo"), diretorio["cargos"])
        pedido["nivel"] = _casar(extraido.get("nivel"), diretorio["niveis"])
        for campo in ("cargo", "nivel"):
            citado = extraido.get(campo)
            if pedido[campo] is None:
                nome = "nível" if campo == "nivel" else campo
                faltas.append(f"O {nome} {citado} não existe no diretório. Qual é o {nome} de {quem}?"
                              if citado else f"Qual é o {nome} de {quem}?")
        if pessoa:
            ctx.state["email"] = email_corporativo(pessoa)

    ctx.state["pedido"] = pedido
    if faltas:
        ctx.state["pergunta"] = " ".join(faltas)
        yield Event(route="perguntar")
        return
    registrar(pedido_id, "pedido_estruturado", {**pedido, "email": ctx.state["email"]})
    yield Event(output=pedido, route=tipo)


@node(rerun_on_resume=True)
async def perguntar(ctx: Context, pergunta: str, conversa: list):
    """Pausa só este ramo e pergunta ao RH (pendência `dado_faltante`)."""
    if not ctx.resume_inputs:
        yield RequestInput(message=pergunta, payload={"tipo": "dado_faltante"})
        return
    resposta = next(iter(ctx.resume_inputs.values()))
    texto = resposta.get("texto", "") if isinstance(resposta, dict) else str(resposta)
    ctx.state["conversa"] = [*conversa, {"pergunta": pergunta, "resposta": texto}]
    ctx.state["tentativas_modelo"] = 0
    yield {"resposta": texto}


@node
def aplicar_politica(ctx: Context, pedido_id: str, pedido: dict) -> dict:
    """Garantia 1: a lista de acessos é calculada em código a partir da política."""
    comuns, sensiveis = acessos_da_politica(pedido["time"], pedido["nivel"])
    ctx.state["plano"] = comuns
    ctx.state["sensiveis"] = sensiveis
    registrar(pedido_id, "politica_aplicada", {"acessos": comuns, "sensiveis": sensiveis})
    return {"acessos": comuns, "sensiveis": sensiveis}


# --- admissão: quatro ramos paralelos + o ramo da aprovação --------------------------

@node
async def criar_email(ctx: Context, pedido_id: str, email: str, plano: dict) -> list:
    ctx.state["criados_email"] = await sistemas.criar_email(pedido_id, email) if plano["email"] else []
    return ctx.state["criados_email"]


@node
async def criar_github(ctx: Context, pedido_id: str, email: str, plano: dict) -> list:
    ctx.state["criados_github"] = await sistemas.criar_github(pedido_id, email, plano["times_github"])
    return ctx.state["criados_github"]


@node
async def criar_chat(ctx: Context, pedido_id: str, email: str, plano: dict) -> list:
    ctx.state["criados_chat"] = await sistemas.criar_chat(pedido_id, email, plano["canais"])
    return ctx.state["criados_chat"]


@node
async def criar_nuvem(ctx: Context, pedido_id: str, email: str, plano: dict) -> list:
    ctx.state["criados_nuvem"] = await sistemas.criar_nuvem(pedido_id, email, plano["papeis_nuvem"])
    return ctx.state["criados_nuvem"]


@node(rerun_on_resume=True)
async def aprovacao(ctx: Context, pedido_id: str, email: str, pedido: dict, sensiveis: dict, gestor: dict):
    """Garantia 2: os sensíveis só são criados depois do "sim" do gestor do time.

    É um ramo irmão dos quatro sistemas: a pausa aqui não segura os demais ramos.
    """
    itens = [f"github:{t}" for t in sensiveis["times_github"]] + [f"nuvem:{p}" for p in sensiveis["papeis_nuvem"]]
    if not itens:
        yield {"decisao": "sem_sensiveis"}
        return
    if not ctx.resume_inputs:
        yield RequestInput(
            message=f"{gestor['nome']}, gestor(a) do time {pedido['time']}: aprova os acessos sensíveis "
                    f"{', '.join(itens)} para {pedido['pessoa']}? Responda aprovado true ou false.",
            payload={"tipo": "aprovacao", "gestor": gestor, "acessos_sensiveis": itens},
        )
        return
    resposta = next(iter(ctx.resume_inputs.values()))
    aprovado = isinstance(resposta, dict) and resposta.get("aprovado") is True
    registrar(pedido_id, "decisao_do_gestor", {"gestor": gestor, "aprovado": aprovado, "acessos_sensiveis": itens})
    criados = []
    if aprovado:
        criados += await sistemas.criar_github(pedido_id, email, sensiveis["times_github"])
        criados += await sistemas.criar_nuvem(pedido_id, email, sensiveis["papeis_nuvem"])
    ctx.state["criados_sensiveis"] = criados
    yield {"decisao": "aprovado" if aprovado else "recusado", "criados": criados}


# --- desligamento: quatro ramos paralelos ------------------------------------------

@node
async def revogar_email(ctx: Context, pedido_id: str, email: str) -> list:
    ctx.state["revogados_email"] = await sistemas.revogar_email(pedido_id, email)
    return ctx.state["revogados_email"]


@node
async def revogar_github(ctx: Context, pedido_id: str, email: str) -> list:
    ctx.state["revogados_github"] = await sistemas.revogar_github(pedido_id, email)
    return ctx.state["revogados_github"]


@node
async def revogar_chat(ctx: Context, pedido_id: str, email: str) -> list:
    ctx.state["revogados_chat"] = await sistemas.revogar_chat(pedido_id, email)
    return ctx.state["revogados_chat"]


@node
async def revogar_nuvem(ctx: Context, pedido_id: str, email: str) -> list:
    ctx.state["revogados_nuvem"] = await sistemas.revogar_nuvem(pedido_id, email)
    return ctx.state["revogados_nuvem"]


@node
def concluir(ctx: Context, pedido_id: str) -> dict:
    ctx.state["situacao"] = "concluido"
    registrar(pedido_id, "pedido_concluido", {})
    return {"situacao": "concluido"}


juncao_admissao = JoinNode(name="juncao_admissao")
juncao_desligamento = JoinNode(name="juncao_desligamento")
ramos_admissao = (criar_email, criar_github, criar_chat, criar_nuvem, aprovacao)
ramos_desligamento = (revogar_email, revogar_github, revogar_chat, revogar_nuvem)

esteira = Workflow(
    name="esteira",
    edges=[
        ("START", preparar, extrator, validar),
        (validar, {
            "perguntar": perguntar,
            "repetir": preparar,
            "admissao": aplicar_politica,
            "desligamento": ramos_desligamento,
        }),
        (perguntar, preparar),
        (aplicar_politica, ramos_admissao, juncao_admissao, concluir),
        (ramos_desligamento, juncao_desligamento, concluir),
    ],
)
