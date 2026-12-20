"""Cliente do diretório da empresa: só pelo servidor MCP, nunca lendo o arquivo."""

import json

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .config import NIMBUS_DIRETORIO_URL
from .trilha import registrar


async def consultar(pedido_id: str, ferramenta: str, **argumentos) -> dict:
    """Chama uma ferramenta do diretório (`listar_times`, `consultar_time`,
    `listar_cargos`, `consultar_colaborador`) e devolve o resultado estruturado."""
    async with streamable_http_client(NIMBUS_DIRETORIO_URL) as (leitura, escrita, _):
        async with ClientSession(leitura, escrita) as sessao:
            await sessao.initialize()
            resultado = await sessao.call_tool(ferramenta, argumentos)
    dados = resultado.structuredContent or json.loads(resultado.content[0].text)
    registrar(pedido_id, "consulta_diretorio", {"ferramenta": ferramenta, "argumentos": argumentos, "resultado": dados})
    return dados
