# Data

Inputs for the ERP Integrator agent. **Everything here is fictional.** CRONUS USA, Inc. is Business Central's demo company; Fabrikam Logistics, Contoso Freight and Tailspin Fulfillment are made-up partners. Email addresses use the reserved `.example` domain.

| Folder | What | Used by |
|---|---|---|
| `partners/<partner>/` | A partner's API contract (OpenAPI) and the onboarding request that starts a run | `intake`, `contract_analyst`; the demo input |
| `kb/` | CRONUS USA's integration knowledge base: standards, security checklist, Business Central playbook, testing standards, onboarding runbook. **These are the master copies.** Edit them here, then re-upload to Blob. | Uploaded to a Blob container that Azure AI Search uses as its knowledge source. Cited as `doc#section` by `integration_planner`, `builder` and `review_panel`. |

The Business Central facts in `kb/bc-api-playbook.md` were checked against the live CRONUS USA environment over the Business Central MCP server (see `spikes/bc_mcp_probe.py`).

## Demo partner: Fabrikam Logistics

- [`fabrikam-logistics.openapi.yaml`](partners/fabrikam-logistics/fabrikam-logistics.openapi.yaml) defines the API Fabrikam's warehouse calls on CRONUS (inbound, RESTlet-style): list ready orders, acknowledge an order, confirm a shipment.
- [`onboarding-request.md`](partners/fabrikam-logistics/onboarding-request.md) is the message that starts the workflow.

What a correct analysis should find, for evals and for checking the demo:
- **Maps cleanly:** order header and ship-to fields, lines (`sku` = `lineObjectNumber`, outstanding quantity = `quantity - shippedQuantity`), `allowPartialShipment` = `partialShipping`, `fabrikamOrderId` = `externalDocumentNumber`.
- **Gap, escalate:** `carrier` and `packages[].trackingNumber` have no API v2.0 field (bc-api-playbook.md#known-api-gaps).
- **Open question, non-blocking:** `serviceLevel` has no Business Central source; shipment methods are Incoterms codes. Default to `STANDARD` as the contract allows.
- **Traps:** don't overwrite a non-empty `externalDocumentNumber`; ready means API status `Open` (UI "Released"); blank dates are `0001-01-01`; `warehouseCode` has nowhere to go and is informational only.

Live demo data (CRONUS USA, set up Dec 7): four orders are released, S-ORD101001, S-ORD101005, S-ORD101010 and S-ORD101013. The ready filter returns three of them. **S-ORD101005 is released but already has `Y-3` in `externalDocumentNumber`**, so it must not appear as ready, and acknowledging it must return 409. Keep it that way: it's a built-in test of the never-overwrite rule.
