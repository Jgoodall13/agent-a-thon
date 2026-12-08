"""Model client factory: every LLM-backed node gets its chat client from here."""

import os
from urllib.parse import urlsplit

from agent_framework.openai import OpenAIChatClient
from azure.identity.aio import DefaultAzureCredential, get_bearer_token_provider

COGNITIVE_SERVICES_SCOPE = "https://cognitiveservices.azure.com/.default"


def account_openai_base_url() -> str:
    """The Foundry *account's* OpenAI v1 route, derived from the project endpoint.

    https://<account>.services.ai.azure.com/api/projects/<project>
      -> https://<account>.services.ai.azure.com/openai/v1/
    """
    parts = urlsplit(os.environ["FOUNDRY_PROJECT_ENDPOINT"])
    return f"{parts.scheme}://{parts.netloc}/openai/v1/"


def make_chat_client() -> OpenAIChatClient:
    """Responses-API client for the model deployment, on the Foundry account route.

    WORKAROUND (2026-12-03, re-checked 2026-12-07): for gpt-6.2-sol, the Foundry *project*
    Responses route returns an empty `output` (and only a reasoning item when tools are
    offered), and Chat Completions rejects function tools ("use /v1/responses"). The
    *account* route's Responses API works for plain output, structured output, function
    tools and reasoning effort, with the same Entra auth. Needs a data role (e.g. Foundry
    User) at *account* scope for whoever runs the agent. See CLAUDE.md "Known issues".
    """
    token_provider = get_bearer_token_provider(DefaultAzureCredential(), COGNITIVE_SERVICES_SCOPE)
    return OpenAIChatClient(
        model=os.environ["AZURE_AI_MODEL_DEPLOYMENT_NAME"],
        base_url=account_openai_base_url(),
        api_key=token_provider,
    )
