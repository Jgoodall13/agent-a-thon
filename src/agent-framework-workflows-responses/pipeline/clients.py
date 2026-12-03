"""Model client factory: every LLM-backed node gets its chat client from here."""

import os

from agent_framework.openai import OpenAIChatCompletionClient
from azure.ai.projects.aio import AIProjectClient
from azure.identity.aio import DefaultAzureCredential


def make_chat_client() -> OpenAIChatCompletionClient:
    """Chat client for the Foundry project's model deployment.

    WORKAROUND (2026-12-03): the Foundry *project* Responses API route returns an empty
    `output: []` for gpt-6.2-sol (the account-level route works fine), so
    `agent_framework.foundry.FoundryChatClient` gets empty replies. Chat Completions on the
    same project route works, with the same Entra auth. Switch back to FoundryChatClient
    once Foundry fixes the project route (see CLAUDE.md "Known issues").
    """
    project_client = AIProjectClient(
        endpoint=os.environ["FOUNDRY_PROJECT_ENDPOINT"],
        credential=DefaultAzureCredential(),
    )
    return OpenAIChatCompletionClient(
        model=os.environ["AZURE_AI_MODEL_DEPLOYMENT_NAME"],
        async_client=project_client.get_openai_client(),
    )
