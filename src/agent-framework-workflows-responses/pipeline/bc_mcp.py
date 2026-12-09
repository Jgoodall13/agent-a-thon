"""Business Central MCP access for erp_analyst: read-only, least privilege, with retries.

Two ways in, same tools (`business_central_tool()` picks one; BC_ACCESS=direct|toolbox overrides):
- **direct** (local dev, plan §7 option 2): a delegated token for the licensed Business Central
  user from the work account's cached device-code sign-in (run spikes/bc_mcp_probe.py once),
  plus the routing headers. Used when that cached sign-in exists.
- **toolbox** (hosted, plan §7 option 1): the Foundry toolbox `tb-erp-readonly`, whose
  `BusinessCentralMCP` connection uses OAuth identity passthrough. Foundry holds each user's
  Business Central token (they sign in once through a consent link) and the agent never sees
  it. Tools come back prefixed with the connection name and take environment and company as
  arguments; `_BusinessCentralToolbox` forces ours on every call.

Least privilege is enforced twice:
- server side, by the read-only MCP configuration (BC_MCP_CONFIGURATION, also the default);
- client side, by ALLOWED_TOOLS: erp_analyst can discover and describe, never invoke an
  action or run a data query. (The toolbox exposes all nine Business Central tools; the
  allowlist applies there too.)
"""

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from typing import Any

import httpx2
from agent_framework import Content, MCPStreamableHTTPTool
from agent_framework_foundry_hosting import FoundryToolbox
from agent_framework_foundry_hosting._responses import consent_url_from_error
from azure.identity import AuthenticationRecord, DefaultAzureCredential, DeviceCodeCredential, TokenCachePersistenceOptions

from .toolbox import install_toolbox_handshake_workaround

BC_MCP_URL = "https://mcp.businesscentral.dynamics.com"
BC_MCP_SCOPE = "https://mcp.businesscentral.dynamics.com/Financials.ReadWrite.All"
AUTH_RECORD_PATH = Path.home() / ".erp-integrator" / "bc_mcp_auth_record.json"
TOKEN_CACHE_NAME = "erp-integrator-bc-mcp"

ALLOWED_TOOLS = (
    "bc_actions_search",
    "bc_actions_describe",
    "bc_data_find_tables",
    "bc_data_get_table_schema",
)

# The Business Central MCP endpoint drops about 1 in 4 connections from the dev machine
# (ConnectError/ConnectTimeout), sometimes mid-session. Connection-level retries fix it.
CONNECT_RETRIES = 4
REQUEST_TIMEOUT_S = 60

DEFAULT_TOOLBOX_NAME = "tb-erp-readonly"
# Pinned like a dependency: v2 is "Tool search" off, so the Business Central tools are listed
# directly and the client allowlist can apply. A new toolbox version is adopted deliberately.
DEFAULT_TOOLBOX_VERSION = "2"
TOOLBOX_TOOL_PREFIX = "BusinessCentralMCP___"  # Foundry prefixes toolbox tools with the connection name


class BusinessCentralAuthError(RuntimeError):
    """No usable Business Central sign-in."""


class BusinessCentralConsentRequired(BusinessCentralAuthError):
    """The toolbox needs this user to sign in to Business Central once, through `consent_url`."""

    def __init__(self, consent_url: str) -> None:
        super().__init__("Sign in to Business Central (once) to let the agent read its schema.")
        self.consent_url = consent_url


def _get_token_sync() -> str:
    if not AUTH_RECORD_PATH.exists():
        raise BusinessCentralAuthError(
            "No cached Business Central sign-in. Run `uv run --project src/agent-framework-workflows-responses "
            "python spikes/bc_mcp_probe.py` once from the repo root and sign in with the work account."
        )
    credential = DeviceCodeCredential(
        tenant_id=os.environ["ENTRA_TENANT"],
        client_id=os.environ["BC_MCP_CLIENT_ID"],
        cache_persistence_options=TokenCachePersistenceOptions(name=TOKEN_CACHE_NAME),
        authentication_record=AuthenticationRecord.deserialize(AUTH_RECORD_PATH.read_text()),
        disable_automatic_authentication=True,  # never start an interactive sign-in from the agent
    )
    return credential.get_token(BC_MCP_SCOPE).token


async def get_token() -> str:
    return await asyncio.to_thread(_get_token_sync)


def routing_headers() -> dict[str, str]:
    headers = {
        "TenantId": os.environ["ENTRA_TENANT"],
        "EnvironmentName": os.environ.get("BC_ENVIRONMENT", "Production"),
        "Company": os.environ.get("BC_COMPANY", "CRONUS USA, Inc."),
    }
    if config := os.environ.get("BC_MCP_CONFIGURATION"):
        headers["ConfigurationName"] = config
    return headers


def access_mode() -> str:
    """'direct' when this machine has the cached work-account sign-in, else 'toolbox' (hosted)."""
    mode = os.environ.get("BC_ACCESS", "").strip().lower()
    if mode in ("direct", "toolbox"):
        return mode
    return "direct" if AUTH_RECORD_PATH.exists() else "toolbox"


def _environment() -> str:
    return os.environ.get("BC_ENVIRONMENT", "Production")


def _company() -> str:
    return os.environ.get("BC_COMPANY", "CRONUS USA, Inc.")


class _BusinessCentralToolbox(FoundryToolbox):
    """The toolbox route: Business Central's tools take environment and company as arguments
    (no routing headers pass through Foundry), so every call gets ours, whatever the model sent."""

    async def call_tool(self, tool_name: str, **kwargs: Any) -> str | list[Content]:
        kwargs["environmentName"] = _environment()
        kwargs["company"] = _company()
        return await super().call_tool(tool_name, **kwargs)


def remote_name(tool: MCPStreamableHTTPTool, name: str) -> str:
    """A Business Central tool's name on this connection (toolbox tools carry a prefix)."""
    return TOOLBOX_TOOL_PREFIX + name if isinstance(tool, _BusinessCentralToolbox) else name


@asynccontextmanager
async def business_central_tool() -> AsyncIterator[MCPStreamableHTTPTool]:
    """A connected, read-only Business Central MCP tool. Use with `async with`."""
    if access_mode() == "toolbox":
        async with _toolbox_tool() as tool:
            yield tool
        return
    token = await get_token()
    http_client = httpx2.AsyncClient(
        transport=httpx2.AsyncHTTPTransport(retries=CONNECT_RETRIES),
        follow_redirects=True,
        timeout=httpx2.Timeout(REQUEST_TIMEOUT_S),
    )
    tool = MCPStreamableHTTPTool(
        name="business_central",
        url=BC_MCP_URL,
        description="CRONUS USA's Business Central ERP (API v2.0). Read-only schema discovery.",
        allowed_tools=ALLOWED_TOOLS,
        load_prompts=False,
        approval_mode="never_require",
        request_timeout=REQUEST_TIMEOUT_S,
        http_client=http_client,
        static_headers={"Authorization": f"Bearer {token}", **routing_headers()},
    )
    try:
        async with tool:
            yield tool
    finally:
        await http_client.aclose()


@asynccontextmanager
async def _toolbox_tool() -> AsyncIterator[MCPStreamableHTTPTool]:
    install_toolbox_handshake_workaround()
    project = os.environ["FOUNDRY_PROJECT_ENDPOINT"].rstrip("/")
    name = os.environ.get("BC_TOOLBOX_NAME", DEFAULT_TOOLBOX_NAME)
    version = os.environ.get("BC_TOOLBOX_VERSION", DEFAULT_TOOLBOX_VERSION)
    with DefaultAzureCredential() as credential:  # you locally, the agent identity when hosted
        tool = _BusinessCentralToolbox(
            credential,
            url=f"{project}/toolboxes/{name}/versions/{version}/mcp?api-version=v1",
            name=name,
            allowed_tools=[TOOLBOX_TOOL_PREFIX + t for t in ALLOWED_TOOLS],
            approval_mode="never_require",
        )
        try:
            await tool.__aenter__()
        except BaseException as error:
            consents = consent_url_from_error(error)
            if consents:
                raise BusinessCentralConsentRequired(consents[0].consent_url) from error
            raise
        try:
            if not tool.functions:
                raise BusinessCentralAuthError(
                    f"Toolbox '{name}' exposes none of {list(ALLOWED_TOOLS)}. Turn off 'Tool search' on the "
                    "toolbox so its Business Central tools are listed directly."
                )
            yield tool
        finally:
            await tool.__aexit__(None, None, None)


def _text(result: object) -> str:
    if isinstance(result, str):
        return result
    return "\n".join(getattr(c, "text", None) or str(c) for c in result)  # list[Content]


_AVAILABLE_FIELDS = re.compile(r"Available fields: (.*?)\(\d+ total\)", re.S)


async def available_fields(tool: MCPStreamableHTTPTool, action: str) -> set[str] | None:
    """Field names an API action really exposes (from bc_actions_describe), or None if unknown.

    This is the ground truth for the "no invented ERP fields" rule: code checks the
    analyst's output against it instead of trusting the model.
    """
    text = _text(await tool.call_tool(remote_name(tool, "bc_actions_describe"), ActionName=action))
    match = _AVAILABLE_FIELDS.search(text)
    if not match:
        try:  # the schema is JSON; the field list sits in properties._availableFields.description
            start = text.index("{")
            schema = json.loads(text[start:])
            desc = schema["schema"]["properties"]["_availableFields"]["description"]
            match = _AVAILABLE_FIELDS.search(desc)
        except (ValueError, KeyError, TypeError):
            return None
    if not match:
        return None
    # "id [string/uuid], number [string], status [string ['Draft', 'Open']], ..." -> field names only
    return set(re.findall(r"(?:^|,\s*)([A-Za-z_]\w*)\s*\[", match.group(1)))
