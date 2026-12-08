"""Spike: sign in to the Business Central MCP server and check what erp_analyst sees.

Proved auth plan option 2 (docs/erp-integrator-plan.md §7): a delegated token for the
licensed BC user plus the routing headers, sent from our own code. It now reuses the
agent's own client (pipeline/bc_mcp.py), so this checks exactly what erp_analyst gets.
Read-only: it lists tools and calls search/describe/schema tools, never anything that writes.

Run from the repo root:
    uv run --project src/agent-framework-workflows-responses python spikes/bc_mcp_probe.py

On first run, sign in with the **work account** (the licensed Business Central user), not
the gmail login. The sign-in is remembered: tokens go in the OS-encrypted MSAL cache, and
only a non-secret account record is written to ~/.erp-integrator/. The agent itself never
starts an interactive sign-in; it needs this cached one (locally).

Settings come from the repo-root .env (gitignored):
    ENTRA_TENANT, BC_MCP_CLIENT_ID, BC_ENVIRONMENT, BC_COMPANY, BC_MCP_CONFIGURATION
"""

import asyncio
import os
import sys
from pathlib import Path

from azure.identity import DeviceCodeCredential, TokenCachePersistenceOptions
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src" / "agent-framework-workflows-responses"))
load_dotenv(REPO / ".env")

from pipeline.bc_mcp import (  # noqa: E402
    AUTH_RECORD_PATH,
    BC_MCP_SCOPE,
    TOKEN_CACHE_NAME,
    available_fields,
    business_central_tool,
    routing_headers,
)


def sign_in_once() -> None:
    """Interactive device-code sign-in, only if there's no cached account record yet."""
    if AUTH_RECORD_PATH.exists():
        return
    credential = DeviceCodeCredential(
        tenant_id=os.environ["ENTRA_TENANT"],
        client_id=os.environ["BC_MCP_CLIENT_ID"],
        cache_persistence_options=TokenCachePersistenceOptions(name=TOKEN_CACHE_NAME),
    )
    print("Sign in with the WORK account (the Business Central user):", flush=True)
    record = credential.authenticate(scopes=[BC_MCP_SCOPE])
    AUTH_RECORD_PATH.parent.mkdir(parents=True, exist_ok=True)
    AUTH_RECORD_PATH.write_text(record.serialize())
    print(f"Signed in as {record.username.partition('@')[0]}@<tenant>", flush=True)  # no tenant domain on screen


def show(label: str, result: object, limit: int = 2500) -> None:
    text = result if isinstance(result, str) else "\n".join(getattr(c, "text", None) or str(c) for c in result)
    print(f"\n--- {label}\n{text[:limit]}{' …' if len(text) > limit else ''}")


async def main() -> None:
    sign_in_once()
    headers = routing_headers()
    print(
        f"Connecting: environment={headers['EnvironmentName']!r} company={headers['Company']!r} "
        f"configuration={headers.get('ConfigurationName', '(default)')!r}"
    )
    async with business_central_tool() as bc:
        print(f"\n{len(bc.functions)} tools erp_analyst can use: {', '.join(f.name for f in bc.functions)}")
        show(
            "bc_actions_search 'sales order' (List actions)",
            await bc.call_tool("bc_actions_search", SearchText="sales order", SearchMode="keyword", ActionType=["List"], Top=20),
        )
        fields = await available_fields(bc, "List_SalesOrders_PAG30028")
        print(f"\n--- salesOrders exposes {len(fields or [])} fields; externalDocumentNumber: {'externalDocumentNumber' in (fields or set())}")
        # 36 = Sales Header. The shipping fields an inbound 3PL integration cares about.
        show(
            "bc_data_get_table_schema 36 (Sales Header, shipping fields)",
            await bc.call_tool(
                "bc_data_get_table_schema",
                tableId=36,
                nameContains=["external", "shipment method", "shipping agent", "tracking"],
            ),
        )


if __name__ == "__main__":
    asyncio.run(main())
