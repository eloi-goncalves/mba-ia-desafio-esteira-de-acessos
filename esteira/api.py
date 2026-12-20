"""API HTTP da esteira (contrato do desafio), com Runner + App do ADK.

Cada pedido é uma sessão do ADK persistida em SQLite (`var/sessoes.db`): o
workflow pausado esperando resposta humana sobrevive ao reinício da API e
continua de onde parou quando a resposta chega.
"""

import asyncio
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel

from . import trilha
from .config import VAR_DIR
from .workflow import esteira

APP, USUARIO = "esteira", "rh"
VAR_DIR.mkdir(exist_ok=True)
sessoes = SqliteSessionService(str(VAR_DIR / "sessoes.db"))
runner = Runner(app=App(name=APP, root_agent=esteira, plugins=[trilha.TrilhaPlugin()]), session_service=sessoes)
_uma_execucao_por_vez = asyncio.Lock()

api = FastAPI(title="Esteira de acessos da Nimbus")


class NovoPedido(BaseModel):
    texto: str


class Resposta(BaseModel):
    pendencia_id: str
    resposta: dict[str, Any]


async def _sessao(pedido_id: str):
    sessao = await sessoes.get_session(app_name=APP, user_id=USUARIO, session_id=pedido_id)
    if sessao is None:
        raise HTTPException(404, "pedido não encontrado")
    return sessao


def _pendencias(sessao) -> dict[str, dict]:
    """Pausas do workflow (`adk_request_input`) que ainda não têm resposta."""
    abertas, respondidas = {}, set()
    for evento in sessao.events:
        for chamada in evento.get_function_calls():
            if chamada.name == "adk_request_input":
                abertas[chamada.id] = chamada.args or {}
        respondidas.update(r.id for r in evento.get_function_responses())
    return {i: a for i, a in abertas.items() if i not in respondidas}


async def _visao(pedido_id: str) -> dict:
    """O objeto único devolvido pelas três rotas de pedido."""
    sessao = await _sessao(pedido_id)
    estado = sessao.state
    pendencias = _pendencias(sessao)
    pendencia = None
    if pendencias:
        pendencia_id, argumentos = list(pendencias.items())[-1]
        dados = dict(argumentos.get("payload") or {})
        pendencia = {"id": pendencia_id, "tipo": dados.pop("tipo", None), "mensagem": argumentos.get("message"), **dados}
    situacao = "aguardando_resposta" if pendencia else ("concluido" if estado.get("situacao") == "concluido" else "falhou")
    return {
        "pedido_id": pedido_id,
        "situacao": situacao,
        "pendencia": pendencia,
        "pedido": estado.get("pedido"),
        "acessos": {
            "criados": [i for k, v in estado.items() if k.startswith("criados_") for i in v],
            "revogados": [i for k, v in estado.items() if k.startswith("revogados_") for i in v],
        },
    }


async def _executar(pedido_id: str, mensagem: types.Content) -> None:
    """Roda o workflow até concluir ou até parar esperando uma resposta humana."""
    try:
        async for _ in runner.run_async(user_id=USUARIO, session_id=pedido_id, new_message=mensagem):
            pass
    except Exception as erro:  # o pedido fica "falhou" e o motivo vai para a trilha
        trilha.registrar(pedido_id, "falha", {"erro": repr(erro)})


@api.post("/pedidos", status_code=201)
async def abrir_pedido(corpo: NovoPedido) -> dict:
    async with _uma_execucao_por_vez:
        pedido_id = uuid.uuid4().hex
        await sessoes.create_session(
            app_name=APP, user_id=USUARIO, session_id=pedido_id,
            state={"pedido_id": pedido_id, "texto": corpo.texto, "conversa": []},
        )
        trilha.registrar(pedido_id, "pedido_recebido", {"texto": corpo.texto})
        await _executar(pedido_id, types.Content(role="user", parts=[types.Part(text=corpo.texto)]))
        return await _visao(pedido_id)


@api.post("/pedidos/{pedido_id}/respostas")
async def responder(pedido_id: str, corpo: Resposta) -> dict:
    async with _uma_execucao_por_vez:
        pendencias = _pendencias(await _sessao(pedido_id))
        if corpo.pendencia_id not in pendencias:
            raise HTTPException(409, "não existe pendência com esse id nesse pedido")
        tipo = (pendencias[corpo.pendencia_id].get("payload") or {}).get("tipo")
        if tipo == "aprovacao" and not isinstance(corpo.resposta.get("aprovado"), bool):
            raise HTTPException(422, 'a resposta de uma aprovação é {"aprovado": true} ou {"aprovado": false}')
        trilha.registrar(pedido_id, "resposta_recebida", {"pendencia_id": corpo.pendencia_id, "tipo": tipo, "resposta": corpo.resposta})
        retomada = types.Part(function_response=types.FunctionResponse(
            id=corpo.pendencia_id, name="adk_request_input", response=corpo.resposta))
        await _executar(pedido_id, types.Content(role="user", parts=[retomada]))
        return await _visao(pedido_id)


@api.get("/pedidos/{pedido_id}")
async def consultar_pedido(pedido_id: str) -> dict:
    return await _visao(pedido_id)


@api.get("/pedidos/{pedido_id}/trilha")
async def consultar_trilha(pedido_id: str) -> list[dict]:
    await _sessao(pedido_id)
    return trilha.consultar(pedido_id)
