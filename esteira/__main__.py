"""`uv run python -m esteira` sobe a API em http://localhost:8000."""

import uvicorn

from .api import api

if __name__ == "__main__":
    uvicorn.run(api, host="127.0.0.1", port=8000)
