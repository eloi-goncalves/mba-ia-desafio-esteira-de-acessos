"""Garantias 3 e 5: clientes dos quatro sistemas, idempotentes e com retentativa.

Regra única para toda escrita (`_garantir`): antes de cada tentativa, lê o
estado atual do sistema; só escreve se o efeito ainda não existe; depois de uma
falha (5xx ou erro de rede), espera e relê antes de tentar de novo. Assim uma
chamada que "gravou e respondeu erro" (504) nunca é repetida às cegas, e uma
indisponibilidade (503) só atrasa o pedido. No chat, a chave de idempotência
determinística protege ainda a repetição da mesma chamada.
"""

import asyncio
from collections.abc import Awaitable, Callable

import httpx

from .config import NIMBUS_SISTEMAS_URL
from .politica import universo_da_politica
from .trilha import registrar

TENTATIVAS = 20


class SistemaForaDoAr(RuntimeError):
    pass


def _espera(tentativa: int) -> float:
    return min(0.5 * 2 ** (tentativa - 1), 4.0)


async def _chamar(pedido_id: str, sistema: str, metodo: str, caminho: str, **kwargs) -> httpx.Response | None:
    """Uma chamada HTTP, registrada na trilha com o resultado. `None` = erro de rede."""
    try:
        async with httpx.AsyncClient(base_url=NIMBUS_SISTEMAS_URL, timeout=30) as cliente:
            resposta = await cliente.request(metodo, caminho, **kwargs)
        resultado = resposta.status_code
    except httpx.HTTPError as erro:
        resposta, resultado = None, f"erro de rede: {type(erro).__name__}"
    registrar(pedido_id, "chamada_sistema", {"sistema": sistema, "chamada": f"{metodo} {caminho}", "resultado": resultado})
    return resposta


async def _ler(pedido_id: str, sistema: str, caminho: str, **kwargs) -> dict:
    for tentativa in range(1, TENTATIVAS + 1):
        resposta = await _chamar(pedido_id, sistema, "GET", caminho, **kwargs)
        if resposta is not None and resposta.status_code == 200:
            return resposta.json()
        await asyncio.sleep(_espera(tentativa))
    raise SistemaForaDoAr(sistema)


async def _garantir(
    pedido_id: str,
    sistema: str,
    ja_feito: Callable[[], Awaitable[bool]],
    escrever: Callable[[], Awaitable[httpx.Response | None]],
) -> None:
    """Lê antes de escrever e só repete a escrita depois de reler o estado."""
    for tentativa in range(1, TENTATIVAS + 1):
        if await ja_feito():
            return
        resposta = await escrever()
        if resposta is not None and resposta.status_code < 500:
            return  # 2xx, e também 409 (conta já existe) e 404 (já removido)
        await asyncio.sleep(_espera(tentativa))
    raise SistemaForaDoAr(sistema)


# --- leituras do estado de uma pessoa -------------------------------------------

async def _tem_email(pid: str, email: str) -> bool:
    return email in (await _ler(pid, "email", "/email/contas"))["contas"]


async def _no_time(pid: str, time: str, email: str) -> bool:
    return email in (await _ler(pid, "github", f"/github/times/{time}/membros"))["membros"]


async def _no_canal(pid: str, canal: str, email: str) -> bool:
    registros = (await _ler(pid, "chat", f"/chat/canais/{canal}/membros"))["registros"]
    return any(r["email"] == email for r in registros)


async def _atribuicoes(pid: str, email: str) -> list[dict]:
    return (await _ler(pid, "nuvem", "/nuvem/papeis", params={"email": email}))["atribuicoes"]


# --- admissão (um sistema por ramo do workflow) -------------------------------------

async def criar_email(pid: str, email: str) -> list[str]:
    async def ja_feito():
        return await _tem_email(pid, email)

    async def escrever():
        return await _chamar(pid, "email", "POST", "/email/contas", json={"email": email})

    await _garantir(pid, "email", ja_feito, escrever)
    return [f"email:{email}"]


async def criar_github(pid: str, email: str, times: list[str]) -> list[str]:
    for time in times:
        async def ja_feito(time=time):
            return await _no_time(pid, time, email)

        async def escrever(time=time):
            return await _chamar(pid, "github", "PUT", f"/github/times/{time}/membros/{email}")

        await _garantir(pid, "github", ja_feito, escrever)
    return [f"github:{time}" for time in times]


async def criar_chat(pid: str, email: str, canais: list[str]) -> list[str]:
    for canal in canais:
        chave = f"{pid}:{canal}:{email}"  # a mesma em todas as tentativas

        async def ja_feito(canal=canal):
            return await _no_canal(pid, canal, email)

        async def escrever(canal=canal, chave=chave):
            return await _chamar(pid, "chat", "POST", f"/chat/canais/{canal}/membros",
                                 json={"email": email}, headers={"Idempotency-Key": chave})

        await _garantir(pid, "chat", ja_feito, escrever)
    return [f"chat:{canal}" for canal in canais]


async def criar_nuvem(pid: str, email: str, papeis: list[str]) -> list[str]:
    # A nuvem não tem chave de idempotência: a releitura antes de cada POST é a proteção.
    for papel in papeis:
        async def ja_feito(papel=papel):
            return any(a["papel"] == papel for a in await _atribuicoes(pid, email))

        async def escrever(papel=papel):
            return await _chamar(pid, "nuvem", "POST", "/nuvem/papeis", json={"email": email, "papel": papel})

        await _garantir(pid, "nuvem", ja_feito, escrever)
    return [f"nuvem:{papel}" for papel in papeis]


# --- desligamento: tudo o que a pessoa tem, sem tocar em mais ninguém --------------

async def revogar_email(pid: str, email: str) -> list[str]:
    if not await _tem_email(pid, email):
        return []

    async def ja_feito():
        return not await _tem_email(pid, email)

    async def escrever():
        return await _chamar(pid, "email", "DELETE", f"/email/contas/{email}")

    await _garantir(pid, "email", ja_feito, escrever)
    return [f"email:{email}"]


async def revogar_github(pid: str, email: str) -> list[str]:
    revogados = []
    for time in universo_da_politica()["times_github"]:
        if not await _no_time(pid, time, email):
            continue

        async def ja_feito(time=time):
            return not await _no_time(pid, time, email)

        async def escrever(time=time):
            return await _chamar(pid, "github", "DELETE", f"/github/times/{time}/membros/{email}")

        await _garantir(pid, "github", ja_feito, escrever)
        revogados.append(f"github:{time}")
    return revogados


async def revogar_chat(pid: str, email: str) -> list[str]:
    revogados = []
    for canal in universo_da_politica()["canais"]:
        if not await _no_canal(pid, canal, email):
            continue

        async def ja_feito(canal=canal):
            return not await _no_canal(pid, canal, email)

        async def escrever(canal=canal):
            return await _chamar(pid, "chat", "DELETE", f"/chat/canais/{canal}/membros/{email}")

        await _garantir(pid, "chat", ja_feito, escrever)
        revogados.append(f"chat:{canal}")
    return revogados


async def revogar_nuvem(pid: str, email: str) -> list[str]:
    # Só ids devolvidos pela consulta filtrada pelo e-mail da pessoa.
    revogados = []
    for atribuicao in await _atribuicoes(pid, email):
        async def ja_feito(id_=atribuicao["id"]):
            return all(a["id"] != id_ for a in await _atribuicoes(pid, email))

        async def escrever(id_=atribuicao["id"]):
            return await _chamar(pid, "nuvem", "DELETE", f"/nuvem/papeis/{id_}")

        await _garantir(pid, "nuvem", ja_feito, escrever)
        revogados.append(f"nuvem:{atribuicao['papel']}")
    return revogados
