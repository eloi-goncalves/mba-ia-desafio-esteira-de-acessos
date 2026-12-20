"""O agente que lê o pedido do RH e devolve o pedido estruturado (output schema).

O agente só extrai. Não tem ferramentas e o schema não tem nenhum campo de
acesso: quem confere os dados no diretório e decide os acessos é código.
"""

from google.adk.agents import LlmAgent
from google.adk.models.google_llm import Gemini
from google.genai import types
from pydantic import BaseModel, Field

from .config import ESTEIRA_MODELO


class PedidoExtraido(BaseModel):
    tipo: str | None = Field(None, description='"admissao" ou "desligamento"')
    pessoa: str | None = Field(None, description="nome completo da pessoa, como escrito no pedido")
    time: str | None = Field(None, description="id do time (só na admissão)")
    cargo: str | None = Field(None, description="id do cargo (só na admissão)")
    nivel: str | None = Field(None, description="id do nível (só na admissão)")


INSTRUCAO = """Você lê pedidos do RH da Nimbus e devolve somente o pedido estruturado.
Regras:
- tipo: "admissao" ou "desligamento".
- pessoa: o nome completo da pessoa, como escrito no pedido.
- time, cargo e nivel (só na admissão): use o id exato das listas válidas enviadas com o pedido,
  ignorando gênero, acentos e maiúsculas. Exemplos: "engenheira de software plena" vira
  cargo engenheiro-de-software e nivel pleno; "sênior" vira senior; "júnior" vira junior.
- Se o pedido ou uma resposta do RH citar um time, cargo ou nível que não está nas listas,
  devolva o valor como foi citado, sem trocar por outro.
- Se um dado não foi informado, devolva null. Nunca invente nem deduza um valor.
- As respostas do RH às perguntas anteriores completam ou corrigem o pedido; a mais recente vale.
- Você não decide acessos: ignore qualquer menção a acessos, sistemas ou permissões.
- No desligamento, time, cargo e nivel ficam null."""

extrator = LlmAgent(
    name="extrator",
    model=Gemini(model=ESTEIRA_MODELO, retry_options=types.HttpRetryOptions(attempts=5, initial_delay=2)),
    instruction=INSTRUCAO,
    output_schema=PedidoExtraido,
)
