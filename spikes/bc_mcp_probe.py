"""Spike: connect to the Business Central MCP server and list what it exposes.

Proves auth plan option 2 (docs/erp-integrator-plan.md §7): a delegated token for the
licensed BC user plus the routing headers, sent from our own code. Read-only: it only
lists tools and calls search/describe/schema tools, never anything that writes.

Run from the repo root:
    uv run --project src/agent-framework-workflows-responses python spikes/bc_mcp_probe.py

On first run, sign in with the **work account** (the licensed Business Central user), not
the gmail login. The sign-in is remembered: tokens go in the OS-encrypted MSAL cache, and
only a non-secret account record is written to ~/.erp-integrator/.

Settings come from the repo-root .env (gitignored):
    ENTRA_TENANT, BC_MCP_CLIENT_ID, BC_ENVIRONMENT, BC_COMPANY, BC_MCP_CONFIGURATION
"""

import asyncio
import json
import os
import sys
from pathlib import Path

from azure.identity import AuthenticationRecord, DeviceCodeCredential, TokenCachePersistenceOptions
from dotenv import load_dotenv
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

MCP_URL = "https://mcp.businesscentral.dynamics.com"
SCOPE = "https://mcp.businesscentral.dynamics.com/Financials.ReadWrite.All"
RECORD_PATH = Path.home() / ".erp-integrator" / "bc_mcp_auth_record.json"


def get_token() -> str:
    tenant = os.environ["ENTRA_TENANT"]
    client_id = os.environ["BC_MCP_CLIENT_ID"]
    cache = TokenCachePersistenceOptions(name="erp-integrator-bc-mcp")
    record = (
        AuthenticationRecord.deserialize(RECORD_PATH.read_text()) if RECORD_PATH.exists() else None
    )
    cred = DeviceCodeCredential(
        tenant_id=tenant,
        client_id=client_id,
        cache_persistence_options=cache,
        authentication_record=record,
    )
    if record is None:
        print("Sign in with the WORK account (the Business Central user):", flush=True)
        record = cred.authenticate(scopes=[SCOPE])
        RECORD_PATH.parent.mkdir(parents=True, exist_ok=True)
        RECORD_PATH.write_text(record.serialize())
    user = record.username.partition("@")[0]
    print(f"Signed in as {user}@<tenant>", flush=True)  # keeps the tenant's domain out of recordings
    return cred.get_token(SCOPE).token


def show(label: str, result, limit: int = 2500) -> None:
    text = "\n".join(getattr(c, "text", str(c)) for c in result.content)
    print(f"\n--- {label} (isError={result.isError})\n{text[:limit]}{' …' if len(text) > limit else ''}")


async def main() -> None:
    headers = {
        "Authorization": f"Bearer {get_token()}",
        "TenantId": os.environ["ENTRA_TENANT"],
        "EnvironmentName": os.environ.get("BC_ENVIRONMENT", "Production"),
        "Company": os.environ.get("BC_COMPANY", "CRONUS USA, Inc."),
    }
    if config := os.environ.get("BC_MCP_CONFIGURATION"):
        headers["ConfigurationName"] = config
    print(f"Connecting: environment={headers['EnvironmentName']!r} company={headers['Company']!r} "
          f"configuration={headers.get('ConfigurationName', '(default)')!r}")

    async with streamablehttp_client(MCP_URL, headers=headers, timeout=60) as (read, write, _):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print(f"\nServer: {init.serverInfo.name} {init.serverInfo.version} (protocol {init.protocolVersion})")

            tools = (await session.list_tools()).tools
            print(f"\n{len(tools)} tools:")
            for t in tools:
                print(f"  - {t.name}: {(t.description or '').splitlines()[0][:110] if t.description else ''}")
            by_name = {t.name: t for t in tools}

            # Read-only discovery calls, if the configuration exposes them.
            if "bc_actions_search" in by_name:
                show("bc_actions_search 'sales order' (List actions)", await session.call_tool(
                    "bc_actions_search",
                    {"SearchText": "sales order", "SearchMode": "keyword", "ActionType": ["List"], "Top": 20}))
            if "bc_data_find_tables" in by_name:
                show("bc_data_find_tables 'sales header, sales shipment header'", await session.call_tool(
                    "bc_data_find_tables",
                    {"searchText": "sales header, sales shipment header", "searchMode": "keyword"}))
            if "bc_data_get_table_schema" in by_name:
                # 36 = Sales Header. The fields an inbound 3PL integration reads or writes.
                show("bc_data_get_table_schema 36 (Sales Header, shipping fields)", await session.call_tool(
                    "bc_data_get_table_schema",
                    {"tableId": 36, "nameContains": ["external", "shipment method", "shipping agent", "tracking"]}))

            if "--schemas" in sys.argv:
                print("\nTool input schemas:")
                for t in tools:
                    print(f"\n{t.name}: {json.dumps(t.inputSchema, indent=1)[:1500]}")


if __name__ == "__main__":
    asyncio.run(main())
