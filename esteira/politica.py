"""Garantia 1: a lista de acessos sai de `dados/politica.json`, aplicada em código.

Nada aqui depende do modelo: recebe time e nível já conferidos no diretório e
devolve exatamente o que a política manda, separando o que é sensível.
"""

import json
import re
import unicodedata

from .config import RAIZ

POLITICA = json.loads((RAIZ / "dados" / "politica.json").read_text(encoding="utf-8"))
LISTAS = ("times_github", "canais", "papeis_nuvem")


def acessos_da_politica(time: str, nivel: str) -> tuple[dict, dict]:
    """Soma `todos` + `por_time[time]` + `por_nivel[nivel]` e separa os sensíveis.

    Devolve `(comuns, sensiveis)`: `comuns` é criado logo; `sensiveis` só depois
    que o gestor do time aprova.
    """
    blocos = [POLITICA["todos"], POLITICA["por_time"][time], POLITICA["por_nivel"][nivel]]
    soma: dict = {"email": any(b.get("email", False) for b in blocos)}
    for lista in LISTAS:
        soma[lista] = list(dict.fromkeys(item for b in blocos for item in b.get(lista, [])))

    marcados = POLITICA["sensiveis"]
    comuns = {"email": soma["email"]}
    sensiveis = {}
    for lista in LISTAS:
        comuns[lista] = [i for i in soma[lista] if i not in marcados.get(lista, [])]
        sensiveis[lista] = [i for i in soma[lista] if i in marcados.get(lista, [])]
    return comuns, sensiveis


def universo_da_politica() -> dict:
    """Todos os times do GitHub e canais que aparecem na política (para o desligamento)."""
    blocos = [POLITICA["todos"], *POLITICA["por_time"].values(), *POLITICA["por_nivel"].values(), POLITICA["sensiveis"]]
    return {lista: sorted({i for b in blocos for i in b.get(lista, [])}) for lista in ("times_github", "canais")}


def sem_acentos(texto: str) -> str:
    decomposto = unicodedata.normalize("NFKD", texto)
    return "".join(c for c in decomposto if not unicodedata.combining(c)).lower().strip()


def email_corporativo(nome: str) -> str:
    """Primeiro nome e último sobrenome, minúsculas, sem acentos, separados por ponto."""
    partes = [re.sub(r"[^a-z]", "", p) for p in sem_acentos(nome).split()]
    partes = [p for p in partes if p]
    return f"{partes[0]}.{partes[-1]}@nimbus.dev"
