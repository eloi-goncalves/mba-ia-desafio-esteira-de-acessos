"""Trilha de auditoria por pedido, gravada em SQLite (`var/esteira.db`).

Sobrevive ao reinício da API. Quem grava:
- os nós de código do workflow: pedido estruturado, política aplicada,
  decisão do gestor e conclusão;
- o cliente dos sistemas: cada chamada HTTP com o resultado;
- a API: o texto recebido e cada resposta humana;
- o `TrilhaPlugin`: as perguntas abertas (pausas do workflow), a saída bruta do
  modelo e erros de nó.
"""

import json
import sqlite3
from datetime import datetime

from google.adk.plugins.base_plugin import BasePlugin

from .config import VAR_DIR

VAR_DIR.mkdir(exist_ok=True)
_BANCO = VAR_DIR / "esteira.db"

with sqlite3.connect(_BANCO) as _conexao:
    _conexao.execute(
        "CREATE TABLE IF NOT EXISTS trilha (seq INTEGER PRIMARY KEY AUTOINCREMENT,"
        " pedido_id TEXT, horario TEXT, etapa TEXT, detalhe TEXT)"
    )


def registrar(pedido_id: str, etapa: str, detalhe: dict) -> None:
    horario = datetime.now().astimezone().isoformat(timespec="milliseconds")
    with sqlite3.connect(_BANCO) as conexao:
        conexao.execute(
            "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
            (pedido_id, horario, etapa, json.dumps(detalhe, ensure_ascii=False, default=str)),
        )


def consultar(pedido_id: str) -> list[dict]:
    with sqlite3.connect(_BANCO) as conexao:
        linhas = conexao.execute(
            "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq", (pedido_id,)
        ).fetchall()
    return [{"horario": h, "etapa": e, "detalhe": json.loads(d)} for h, e, d in linhas]


class TrilhaPlugin(BasePlugin):
    """Plugin do Runner: registra o que passa pelos eventos e pelo modelo.

    A saída do agente não chega ao plugin como saída de nó (o Runner limpa
    `event.output` antes do callback), por isso o pedido estruturado é gravado
    pelo nó `validar` em `workflow.py`, e aqui fica só a resposta bruta do modelo.
    """

    def __init__(self) -> None:
        super().__init__(name="trilha")

    async def on_event_callback(self, *, invocation_context, event):
        pedido_id = invocation_context.session.id
        for chamada in event.get_function_calls():
            if chamada.name == "adk_request_input":
                argumentos = chamada.args or {}
                registrar(pedido_id, "pergunta_aberta", {
                    "pendencia_id": chamada.id,
                    "mensagem": argumentos.get("message"),
                    "dados": argumentos.get("payload"),
                })
        if event.error_code:
            registrar(pedido_id, "erro_no_workflow", {"codigo": event.error_code, "mensagem": event.error_message})
        return None

    async def after_model_callback(self, *, callback_context, llm_response):
        if llm_response.content and llm_response.content.parts:
            texto = "".join(p.text or "" for p in llm_response.content.parts if not p.thought)
            registrar(callback_context.session.id, "resposta_do_modelo", {"texto": texto})
        return None
