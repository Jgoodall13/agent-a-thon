# Handoff: Business Central setup (Dec 3, 2026, evening)

Jacob and Claude (desktop, acting as PM) set up the ERP tonight. This note records what was done, what we found, and the decisions that change **plan v1**. Apply these updates to `CLAUDE.md` and the plan.

## What we did
1. **Stayed on Jacob's personal account, not Goodall Automation.** The Foundry project, GitHub and now the ERP all live in Jacob's personal setup. The Goodall Automation tenant is not used for this project.
2. **Created a work account in the Foundry tenant.** The personal Azure "Default Directory" only had Jacob's gmail as an external (`#EXT#`) user, and Business Central rejects consumer email addresses. So we created a new member user:
   - UPN: `jacob@<tenant>.onmicrosoft.com`
   - Role: Global Administrator · Usage location: United States · MFA enabled
   - It has **no Azure RBAC** on the "Personal Lab" subscription. Jacob keeps using his gmail login for Azure and Foundry work.
3. **Signed up for the Business Central trial** with that account. Sign-up recognized the existing tenant ("Looks like you're already a Microsoft customer") and did **not** create a new tenant.

## What we found
| Item | Value |
|---|---|
| Entra tenant (Foundry **and** BC) | ENTRA_TENANT ✅ same tenant |
| Foundry subscription | Personal Lab |
| BC version | US Business Central 29.1 (Platform 29.0, Application 29.1) |
| BC environment | `Production` (trial) |
| BC company | **CRONUS USA, Inc.** (standard demo data: ~20 sales orders, customers, items) |
| Trial type | Viral trial in the demo company. It doesn't expire as long as we **stay in CRONUS** and don't switch to the 30-day "my company" trial. It is deleted after 45 days unused. |
| Partner order ID field | **External Document No.** is on the sales order header, so it maps to `externalDocumentNumber` in API v2.0. The acknowledgement endpoint is covered. |

## Decisions (these change plan v1)
1. **ERP = Dynamics 365 Business Central** in the same tenant as Foundry. Odoo 20 (built-in `/mcp` with a static API key) is the **fallback only** if the BC MCP auth spike fails completely.
2. **No tenant move.** Plan §7's "move Foundry to Goodall Automation" and decisions #1–#2 in §14 are resolved: everything stays in tenant `<ENTRA_TENANT in .env>`. That makes the BC MCP auth options simpler. Same-tenant was the precondition for option 1 (toolbox `UserEntraToken`).
3. **No sandbox environment.** The trial's `Production` environment is throwaway demo data; treat it as dev. If test postings mess up the data, create a sandbox later by copying Production. Use **`Production`** as the `EnvironmentName` routing header for BC MCP.
4. **"Us" = CRONUS USA, Inc.**, not Northwind Traders. The BC screens and recorded demo will show CRONUS, so the story should match. Update plan §3: CRONUS USA, Inc. is the company that runs BC, Fabrikam Logistics is the 3PL partner, and Contoso Freight, Tailspin Fulfillment, etc. are eval partners. Don't rename the BC company.
5. **The package-tracking gap is parked.** It's not core to the demo; the workflow is what matters. The shipment endpoint can store tracking in an existing field, or we decide later. The "designed gap" escalation can move to another missing field, or stay as is if the Phase 0 spike confirms it. Don't spend Phase 0 time on it.

## New issue found: email needs a mailbox
`jacob@<tenant>.onmicrosoft.com` has **no Microsoft 365 license, so no Exchange mailbox**. The Outlook toolbox connector (`SendEmailV2`) needs one. Options:
- (a) Assign an M365 Business Basic license to `jacob@` (paid, small monthly cost). Jacob is fine paying for 1–2 months.
- (b) Use cut line #1 (board + PR comments only, no email).

**Not decided yet.** Ask Jacob before Phase 3. Don't block Phases 0–2 on it.

## Next up (Phase 0, Jacob + Claude Code)
1. **Enable the BC MCP server** and create a **read-only** configuration for `erp_analyst` (see the "configure MCP server" doc in plan §Sources).
2. **Register the Entra app(s)** in tenant `<ENTRA_TENANT in .env>`:
   - For BC MCP: a delegated app with `Financials.ReadWrite.All` and admin consent (Jacob is Global Admin via `jacob@`).
   - For the generated adapter's runtime calls: a separate service-to-service app, registered on BC's **Microsoft Entra Applications** page with a scoped permission set.
3. **BC MCP auth spike** (45-minute timebox, options in plan §7). Routing headers: `TenantId=<ENTRA_TENANT in .env>`, `EnvironmentName=Production`, `Company=CRONUS USA, Inc.`
4. **Unblock Phase 1 now:** if the spike runs long, give `erp_analyst` a read-only function tool over the BC API v2.0 `$metadata` endpoint so analysis work isn't waiting on MCP.

## PM notes still open (from the plan v1 review)
- Phase 0 was underestimated. Prioritize what Phase 1 needs (KB docs, Fabrikam contract, Search index, ERP schema source). GitHub and Outlook can wait until just before Phase 3.
- Spend 15 minutes testing the MAF bump (core 1.17 → 1.26) on a branch. If the hosting package doesn't pin it, use `GroupChatBuilder` instead of the custom round-robin.
- GitHub: use a **fine-grained PAT** scoped to the one repo plus the project, not a classic `repo` PAT. It fits the least-privilege story.
- Budget 2–3 hours for the submission doc and recorded demo. Record a working demo as soon as the happy path runs end to end.
- Jacob has the weekend free, so there's more than 10 hours. Keep the cut lines anyway, and put the extra time into evals and the write-up, not more features.