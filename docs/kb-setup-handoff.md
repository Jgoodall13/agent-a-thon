# Handoff: Knowledge base (Foundry IQ) setup (Dec 7, 2026)

Jacob and Claude (desktop, acting as PM) set up the RAG knowledge base in the portal tonight. This note covers everything that now exists, the decisions behind it, and what's left for code. The Business Central handoff from Dec 3 is still current. This adds to it.

## What exists now

| Thing | Name / value | Notes |
|---|---|---|
| Resource group | `Agent-A-Thon` | Sub: Personal Lab, East US. (IDs deliberately not written here: `az account show --query "{sub:id, tenant:tenantId}"`) |
| Foundry resource | `aif-agent-a-thon` | |
| Foundry project | `proj-agent-a-thon` | |
| Search service (Foundry IQ) | `proj-agent-a-thon-srch-lxxm` | Endpoint `https://proj-agent-a-thon-srch-lxxm.search.windows.net`. API access control: **Both** (RBAC + keys). System-assigned identity ON |
| Storage account | `stagentathonkb` | Containers: `cronus-kb` (5 KB docs), `partner-contracts` |
| Embedding deployment | `text-embedding-3-large` | Global Standard, in `aif-agent-a-thon` |
| Project → search connection | Foundry IQ resource connected with **Project Managed Identity** | No API key used |
| Knowledge source | `ks-cronus-standards` | Azure Blob Storage, container `cronus-kb`, auth = search service system-assigned identity, extraction = Minimal, embeddings = `text-embedding-3-large`, no chat model |
| Indexer | `ks-cronus-standards-indexer` | **Success, 5/5 docs, 0 errors** |
| Knowledge base | `kb-cronus-standards` | Source: `ks-cronus-standards`. Output: **extractive data** (answer synthesis isn't offered for new KBs). Retrieval reasoning effort: **Minimal**, no chat model, no retrieval instructions |
| Hosted agent identity | `agent-framework-workflows-responses-AgentIdentity` | Object ID `e38ff116-14c4-448a-8279-2e08282cbf08` |

KB docs in `cronus-kb`: `bc-api-playbook.md`, `integration-standards.md`, `partner-onboarding-runbook.md`, `security-checklist.md`, `testing-standards.md`.

## Identity and role map (no keys anywhere in the chain)

| Identity | Role | Scope | Why |
|---|---|---|---|
| Foundry project MI (`aif-agent-a-thon/projects/proj-agent-a-thon`) | Search Index Data Reader, Search Index Data Contributor, Search Service Contributor | Search service | Project-level KB management/queries |
| Search service MI (`proj-agent-a-thon-srch-lxxm`) | Storage Blob Data Reader | `stagentathonkb` | Indexer reads blobs |
| Search service MI | Cognitive Services OpenAI User | `aif-agent-a-thon` | Embeddings during indexing |
| **Hosted agent identity** (`...-AgentIdentity`, `e38ff116-...`) | Search Index Data Reader | Search service | Agent calls the KB MCP endpoint at runtime |
| **Hosted agent identity** | Foundry User | Project `proj-agent-a-thon` | Granted Dec 3 (model calls on the project route) |
| **Hosted agent identity** | Foundry User | Account `aif-agent-a-thon` | **Not granted yet; needed before the next deploy.** Since Dec 7 the model is called on the *account* route (gpt-6.2-sol workaround, CLAUDE.md) |
| **Hosted agent identity** | Storage Blob Data Reader | Container `stagentathonkb/partner-contracts` only | **Not granted yet; needed before the next deploy.** `contract_analyst` and `erp_analyst` read the partner contract. Container scope keeps the agent out of `cronus-kb` (it gets the KB through Search, never the raw blobs) |
| Foundry resource MI (`aif-agent-a-thon`) | Search Index Data Reader | Search service | Assigned by mistake. **Remove it** before the write-up, so the least-privilege table has no unexplained rows |
| Jacob (user) | Search Index Data Contributor, Search Service Contributor | Search service | Portal work |

The agent identity shows up in IAM as type "Service principal." That's normal: Entra agent identities are service principals under the hood. **No app registration, secret, or credential was created.** Foundry manages the identity, and we only assigned it a role.

## Decisions
1. **Managed identity, not API keys,** for every connection. This supports the "no shared secrets" story. (Search still allows keys via "Both"; see hardening below.)
2. **Only `cronus-kb` is indexed.** `partner-contracts` is deliberately **not** a knowledge source: contracts are *inputs* for `contract_analyst` (via `fetch_contract`), not reference knowledge. Indexing them would add noise to standards retrieval and **leak the eval contracts with planted defects** into search. **Confirmed (Claude Code):** `partner-contracts` is the `fetch_contract` backing store (`pipeline/contracts.py`). Blobs live at `<partner-slug>/<file>`, names are validated and size-capped, and the model never fetches a URL itself.
3. **Minimal reasoning effort, no planning model.** The agents write precise queries, and there's one source, so there's nothing to route. If retrieval quality is weak in testing, switch the KB to **Low** and add `gpt-6.2-sol`. That's a config change, not a rebuild.
4. **Extractive output.** Agents get raw chunks with sources and do their own `doc#section` citations.
5. **The toolbox is built in code, not the portal.** Jacob started a portal toolbox, which pre-filled `web_search`, `code_interpreter`, and `FoundryMCPServerpreview`. We cancelled it. None of those belong in this agent (no web egress, the agent never executes code, no Foundry admin access). The catalog tools "Azure AI search" (raw index, skips the KB) and "Azure - Foundry IQ" (Logic Apps connector) are also the wrong path.

## Next for code (Claude Code)
Follow Microsoft's quickstart **"Add a Foundry IQ knowledge base to a hosted agent with a toolbox"** (sample: `agent-framework-foundry-iq-knowledge-base-responses`):
1. **Project connection** (RemoteTool) targeting the KB MCP endpoint, auth type **`agentic-identity`** (it forwards the agent's identity and rejects user tokens on purpose):
   ```
   https://proj-agent-a-thon-srch-lxxm.search.windows.net/knowledgebases/kb-cronus-standards/mcp?api-version=2025-11-01-preview
   ```
   That api-version is from the docs. **Check whether a newer one exists.**
   **Checked (Claude Code, Dec 7):** use **`2026-05-01-preview`**. It works and the tool now takes 1–3 queries (was 1–4). The GA `2026-04-01` doesn't serve the MCP endpoint (MCP error on initialize). `2025-11-01-preview` still works.
2. **Toolbox** `tb-erp-knowledge` exposing only `knowledge_base_retrieve`. Agent reads `TOOLBOX_ENDPOINT`.
3. **Put it all in an azd `postprovision` hook** (connection + toolbox + role assignment) like the sample. It's reproducible and better for the Architect write-up than portal clicks.
4. **Make the agent-identity role assignment part of the hook.** The identity can change if the agent is recreated or renamed. The portal member picker can't find agent identities; use the CLI:
   ```powershell
   $searchId = az search service show -n proj-agent-a-thon-srch-lxxm -g Agent-A-Thon --query id -o tsv
   az role assignment create --assignee-object-id <agent-identity-object-id> `
     --assignee-principal-type ServicePrincipal --role "Search Index Data Reader" --scope $searchId
   ```
   (The object ID is in Foundry portal → Agents → agent → Details → Identity and access.)
5. **Smoke test:** ask a planner-style question ("what's our idempotency key standard?") and confirm the citations come back from `integration-standards.md`.

**Architecture suggestion (PM):** use **one toolbox per permission tier**, not one big toolbox. `tb-erp-knowledge` (read-only KB) is for planner, builders, and the review panel. Later, `tb-github-write` is for only `publisher` and `release`. Least privilege is then enforced by the platform, not just by which tools the code passes to each node.

## Claude Code's review (Dec 7)
**Smoke test passed.** The KB MCP endpoint answers "idempotency key standard" with the right chunk from `integration-standards.md#idempotency`. The call goes straight to the endpoint with an Entra token (scope `https://search.azure.com/.default`), no keys. Every chunk comes back with its source blob URL (`.../cronus-kb/<doc>.md`), so `doc#section` citations can be checked in code, the same way `erp_analyst` checks fields against the live schema.

**Toolbox vs direct, recommendation:** wire the KB **directly** now (`pipeline/knowledge.py`, an `MCPStreamableHTTPTool` like `bc_mcp.py`), and bring in toolboxes in Phase 0b with GitHub.
- **One code path.** `DefaultAzureCredential` is Jacob locally and the agent identity when hosted, and both already have read access to the index. A toolbox with `agentic-identity` auth rejects user tokens, so local runs and local evals couldn't reach the KB through it.
- **Per-tier toolboxes still make sense, starting with GitHub.** `tb-github-write` would hold the GitHub credential, so no PAT ever sits in the container, and only `publisher`/`release` would get its endpoint. That's where the platform-enforced least-privilege story is strongest.
- **Swapping the KB to `tb-erp-knowledge` later is an env-var change** (`KB_MCP_URL`) plus a token scope, if we want it in the write-up.
- **Done the same evening:** `pipeline/knowledge.py`. `integration_planner` is real and grounded in the KB, and `erp_analyst` checks the playbook before it declares a gap. Code keeps only citations whose heading appears in retrieved text (all of them did on the Fabrikam run).

**Role grants: use a script, run after deploy, not a `postprovision` hook.** The agent identity only exists once the agent is deployed, so the grants belong after deploy. `scripts/grant-agent-roles.ps1` reads the principal ID from `azd ai agent show` and applies every agent-identity row in the table above. It's idempotent. Wiring it as a `postdeploy` hook in `azure.yaml` is Jacob's call.

## Open items
- [x] Claude Code: confirm what `partner-contracts` is for. (Decision 2: it's the `fetch_contract` store.)
- [x] Resource group shows **"Deployments: 1 Failed."** Checked by Claude Code: it's `Failure-Anomalies-Alert-Rule-Deployment-*` from **Dec 3**, the App Insights smart-detection alert rule that `azd` tries to create. It failed because the subscription isn't registered for `Microsoft.AlertsManagement`. Nothing from the KB setup is half-created. It's safe to ignore. To fix it, run `az provider register -n Microsoft.AlertsManagement`. Failure alerts would be a nice touch for the observability section.
- [ ] Grant the hosted agent identity its two missing roles (account-scope Foundry User, `partner-contracts` Blob reader) before the next deploy.
- [ ] Remove the mistaken Foundry resource MI role on Search.
- [ ] Guardrail on the toolbox (tool call/response intervention): later, for the governance story.
- [ ] Optional hardening for the write-up, **only after everything works end to end**:
  - Search service API access control → **RBAC only** (removes keys entirely). Confirm nothing (portal, indexer, toolbox) still needs keys first.
  - Storage account → disable **shared key access**. Same caveat.

## For the submission write-up
The identity and role map above is a concrete least-privilege example: three identities (project, search service, agent), each with only the roles its job needs, and no stored secrets. Include it as a table or diagram.