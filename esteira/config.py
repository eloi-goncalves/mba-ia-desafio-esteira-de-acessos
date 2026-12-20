"""Configuração da esteira, lida do ambiente (e do `.env` na raiz do projeto)."""

import os
from pathlib import Path

from dotenv import load_dotenv

RAIZ = Path(__file__).resolve().parent.parent
"""Raiz do projeto (onde ficam `pyproject.toml`, `dados/` e `var/`)."""

load_dotenv(RAIZ / ".env")

NIMBUS_SISTEMAS_URL = os.getenv("NIMBUS_SISTEMAS_URL", "http://localhost:8100")
NIMBUS_DIRETORIO_URL = os.getenv("NIMBUS_DIRETORIO_URL", "http://localhost:8765/mcp")

ESTEIRA_MODELO = os.getenv("ESTEIRA_MODELO", "gemini-3.6-flash")
"""Modelo Gemini usado pelo agente que lê o pedido."""

VAR_DIR = RAIZ / "var"
"""Dados de execução (sessões, trilha); ignorado pelo Git."""
