"""Business Central MCP access for erp_analyst: read-only, least privilege, with retries.

Auth is plan §7 option 2: a delegated token for the licensed Business Central user plus
the routing headers. Locally that's the work account's cached device-code sign-in (run
spikes/bc_mcp_probe.py once to create it). Hosted auth is still open (plan §7).

Least privilege is enforced twice:
- server side, by the read-only MCP configuration (BC_MCP_CONFIGURATION, also the default);
- client side, by ALLOWED_TOOLS: erp_analyst can discover and describe, never invoke an
  action or run a data query.
"""

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx2
from agent_framework import MCPStreamableHTTPTool
from azure.identity import AuthenticationRecord, DeviceCodeCredential, TokenCachePersistenceOptions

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


class BusinessCentralAuthError(RuntimeError):
    """No usable Business Central sign-in."""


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


@asynccontextmanager
async def business_central_tool() -> AsyncIterator[MCPStreamableHTTPTool]:
    """A connected, read-only Business Central MCP tool. Use with `async with`."""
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
    text = _text(await tool.call_tool("bc_actions_describe", ActionName=action))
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
