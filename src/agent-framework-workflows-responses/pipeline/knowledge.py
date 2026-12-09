"""CRONUS knowledge base (Foundry IQ on Azure AI Search): grounding with checkable citations.

The KB is `kb-cronus-standards`. Its MCP endpoint has one tool, knowledge_base_retrieve, which
returns extractive chunks with the source blob of each. Agents don't call it directly. They get
`search_standards`, which:
- labels every chunk with its document, and every heading in it with the anchor to cite
  ([cite: doc#section]);
- records what was retrieved, so code can check each citation an agent writes against text it
  actually saw (the KB counterpart of erp_analyst's live-schema field check);
- is bounded: at most MAX_QUERIES per call and a per-agent call budget.

Auth is Entra only: DefaultAzureCredential is you locally and the agent identity when hosted
(Search Index Data Reader on the service). No keys. KB_MCP_URL overrides the endpoint, e.g. to
go through a Foundry toolbox later.
"""

import hashlib
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Annotated
from urllib.parse import urlsplit

import httpx2
from agent_framework import FunctionTool, MCPStreamableHTTPTool, tool
from azure.identity.aio import DefaultAzureCredential
from pydantic import Field

DEFAULT_KB_MCP_URL = (
    "https://proj-agent-a-thon-srch-lxxm.search.windows.net/knowledgebases/kb-cronus-standards/mcp"
    "?api-version=2026-05-01-preview"
)
SEARCH_SCOPE = "https://search.azure.com/.default"
RETRIEVE_TOOL = "knowledge_base_retrieve"
MAX_QUERIES = 3  # the endpoint's own limit on 2026-05-01-preview
CONNECT_RETRIES = 4
REQUEST_TIMEOUT_S = 60

_SECTION_HEADING = re.compile(r"^(#{2,3})[ \t]+(.+?)[ \t]*$", re.M)  # ## and ###; # is the doc title


def anchor(heading: str) -> str:
    """GitHub-style heading anchor: 'External Document No.' -> 'external-document-no'."""
    text = re.sub(r"[^\w\s-]", "", heading.strip().lower())
    return re.sub(r"\s", "-", text)


@dataclass
class Chunk:
    doc: str
    content: str

    @property
    def key(self) -> str:
        return f"{self.doc}:{hashlib.sha1(self.content.encode()).hexdigest()}"

    @property
    def anchors(self) -> list[str]:
        return [f"{self.doc}#{anchor(h)}" for _, h in _SECTION_HEADING.findall(self.content)]

    def for_model(self) -> str:
        body = _SECTION_HEADING.sub(lambda m: f"{m.group(0)}   [cite: {self.doc}#{anchor(m.group(2))}]", self.content)
        if not body.lstrip().startswith("#"):
            body = "(continues a section that starts earlier in the document)\n" + body
        return f"=== {self.doc}\n{body.strip()}"


def parse_retrieve_result(result: object) -> list[Chunk]:
    """knowledge_base_retrieve -> chunks with their source document's file name.

    The result is several text parts: one JSON array of {ref_id, content}, then one JSON
    {kind: 'reference', ref_id, uri} per chunk, where uri is the source blob.
    """
    parts = [result] if isinstance(result, str) else [getattr(c, "text", None) or "" for c in result]
    contents: dict[object, str] = {}
    sources: dict[object, str] = {}
    for part in parts:
        try:
            data = json.loads(part)
        except ValueError:
            continue
        if isinstance(data, list):
            contents.update({item.get("ref_id"): item["content"] for item in data if isinstance(item, dict) and "content" in item})
        elif isinstance(data, dict) and data.get("kind") == "reference":
            uri = data.get("uri") or (data.get("sourceData") or {}).get("blob_url", "")
            sources[data.get("ref_id")] = urlsplit(uri).path.rsplit("/", 1)[-1] or "unknown"
    return [Chunk(doc=sources.get(ref, "unknown"), content=text) for ref, text in contents.items()]


@dataclass
class KnowledgeBase:
    """A connected KB plus the record of everything retrieved through it."""

    mcp: MCPStreamableHTTPTool
    chunks: dict[str, Chunk] = field(default_factory=dict)
    queries: list[str] = field(default_factory=list)
    shown: set[str] = field(default_factory=set)  # chunks already returned to the model

    async def retrieve(self, queries: list[str]) -> list[Chunk]:
        queries = [q.strip() for q in queries if q.strip()][:MAX_QUERIES]
        self.queries += queries
        chunks = parse_retrieve_result(await self.mcp.call_tool(RETRIEVE_TOOL, queries=queries))
        for chunk in chunks:
            self.chunks.setdefault(chunk.key, chunk)
        return chunks

    async def prefetch(self, citations: list[str]) -> str:
        """Retrieve the sections behind doc#section citations, for a prompt. Marks them as shown.

        One query per citation ('integration standards: idempotency'), MAX_QUERIES per call.
        Cheaper than letting the model search for sections the plan already names.
        """
        queries = [
            f"{doc.removesuffix('.md').replace('-', ' ')}: {section.replace('-', ' ')}"
            for doc, _, section in (c.partition("#") for c in dict.fromkeys(citations))
            if section
        ]
        found: dict[str, Chunk] = {}
        for i in range(0, len(queries), MAX_QUERIES):
            found.update({c.key: c for c in await self.retrieve(queries[i : i + MAX_QUERIES])})
        new = [c for c in found.values() if c.key not in self.shown]
        self.shown.update(c.key for c in new)
        return "\n\n".join(c.for_model() for c in new)

    @property
    def anchors(self) -> set[str]:
        return {a for chunk in self.chunks.values() for a in chunk.anchors}

    def check(self, citations: list[str]) -> tuple[list[str], list[str]]:
        """Split citations into (grounded, ungrounded). Grounded = a heading in retrieved text."""
        seen = self.anchors
        grounded, ungrounded = [], []
        for citation in dict.fromkeys(c.strip().strip("`") for c in citations if c.strip()):
            (grounded if citation in seen else ungrounded).append(citation)
        return grounded, ungrounded

    def search_tool(self, max_calls: int) -> FunctionTool:
        async def search_standards(
            queries: Annotated[
                list[str],
                Field(
                    min_length=1,
                    max_length=MAX_QUERIES,
                    description=f"1 to {MAX_QUERIES} short, specific searches, each about one topic.",
                ),
            ],
        ) -> str:
            chunks = list({c.key: c for c in await self.retrieve(queries)}.values())
            if not chunks:
                return "No results. Try other wording."
            new = [c for c in chunks if c.key not in self.shown]
            self.shown.update(c.key for c in new)
            parts = [c.for_model() for c in new]
            if len(new) < len(chunks):
                parts.append(f"({len(chunks) - len(new)} excerpt(s) you already have were left out.)")
            return "\n\n".join(parts)

        return tool(
            search_standards,
            name="search_standards",
            description=(
                "Search CRONUS USA's integration knowledge base: integration standards, security checklist, "
                "Business Central API playbook, testing standards and partner onboarding runbook. Returns "
                "excerpts; each heading shows the anchor to cite as [cite: doc#section]."
            ),
            approval_mode="never_require",
            max_invocations=max_calls,
        )


@asynccontextmanager
async def knowledge_base() -> AsyncIterator[KnowledgeBase]:
    """A connected knowledge base. Use with `async with`."""
    async with DefaultAzureCredential() as credential:
        token = (await credential.get_token(SEARCH_SCOPE)).token
    http_client = httpx2.AsyncClient(
        transport=httpx2.AsyncHTTPTransport(retries=CONNECT_RETRIES),
        timeout=httpx2.Timeout(REQUEST_TIMEOUT_S),
    )
    mcp = MCPStreamableHTTPTool(
        name="cronus_kb",
        url=os.environ.get("KB_MCP_URL", DEFAULT_KB_MCP_URL),
        allowed_tools=(RETRIEVE_TOOL,),
        load_prompts=False,
        approval_mode="never_require",
        request_timeout=REQUEST_TIMEOUT_S,
        http_client=http_client,
        static_headers={"Authorization": f"Bearer {token}"},
    )
    try:
        async with mcp:
            yield KnowledgeBase(mcp)
    finally:
        await http_client.aclose()
