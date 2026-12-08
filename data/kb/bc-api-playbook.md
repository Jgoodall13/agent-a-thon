# CRONUS USA Business Central API Playbook

Owner: Integration Engineering · Version 1.6 · How CRONUS integrations read from and write to Business Central. Fictional sample document; the Business Central facts in it were checked against a live CRONUS USA environment (API v2.0) in December 2026.

## Ground rules

- Use the standard **API v2.0** only. Never call OData web services or unpublished endpoints.
- **Only use fields that the API actually exposes.** Check the entity's field list. An API's prose description is not a field list: the `salesShipments` description mentions "tracking details", but the entity has no tracking field. Business Central rejects unknown properties with 400 ("Could not find a property named ...").
- A field that exists in a Business Central table but not in the API is a **gap**, not something to work around. See [Known API gaps](#known-api-gaps).

## Connection

- Base URL: `https://api.businesscentral.dynamics.com/v2.0/{tenantId}/{environment}/api/v2.0/companies({companyId})/`
- `tenantId`, `environment` and `companyId` come from configuration. CRONUS USA's environment is `Production`.
- Auth: OAuth 2.0 client credentials with scope `https://api.businesscentral.dynamics.com/.default`, as the adapter's own app registration (security-checklist.md#business-central-access).

## Entities CRONUS integrations use

| Entity | Path | Notes |
|---|---|---|
| Sales orders | `salesOrders` | Header. Key fields below. |
| Sales order lines | `salesOrders({id})/salesOrderLines` | One row per line. |
| Sales shipments | `salesShipments` | Posted shipments. **Read-only.** |
| Customers | `customers` | |
| Items | `items` | `number` is the SKU. |
| Shipment methods | `shipmentMethods` | Incoterms-style codes; see [Shipment methods](#shipment-methods). |

Sales order header fields used by 3PL integrations: `id`, `number`, `externalDocumentNumber`, `orderDate`, `requestedDeliveryDate`, `customerNumber`, `customerName`, `shipToName`, `shipToContact`, `shipToAddressLine1`, `shipToAddressLine2`, `shipToCity`, `shipToState`, `shipToPostCode`, `shipToCountry`, `phoneNumber`, `email`, `partialShipping`, `shipmentMethodId`, `status`, `fullyShipped`.

Sales order line fields: `sequence`, `lineType`, `lineObjectNumber`, `description`, `unitOfMeasureCode`, `quantity`, `shipQuantity`, `shippedQuantity`.

Note that `salesOrders` has `shipmentMethodId` (a GUID), while `salesShipments` has `shipmentMethodCode`. Don't mix them up.

## Order status

API v2.0 `status` values don't match the names in the Business Central UI:

| API `status` | UI status | Meaning for a 3PL |
|---|---|---|
| `Draft` | Open | Still being edited. Not ready. |
| `In Review` | Pending Approval | Not ready. |
| `Open` | **Released** | Ready to fulfil. |

So "released for shipping" is `status eq 'Open'`. (Verified: orders released in the UI come back from the API as `Open`.)

## External Document No.

`externalDocumentNumber` (Sales Header field "External Document No.", up to 35 characters) is where CRONUS stores the **fulfilling 3PL's order reference** on 3PL-fulfilled orders.

- Write it only when it's empty.
- Some older orders already carry a value there, such as a customer purchase-order number. **Never overwrite a non-empty value.** If it already holds the same 3PL reference, the write is a no-op. If it holds anything else, reject the request (409 in a partner API).
- Validate the length (35) before writing.

## Ready orders

An order is ready for a 3PL when it is released and not yet acknowledged:

```
GET salesOrders?$filter=status eq 'Open' and externalDocumentNumber eq ''&$orderby=orderDate asc
```

- Page with `$top` and `$skip`, or follow `@odata.nextLink`.
- Fetch lines per order, and send only `lineType eq 'Item'` lines; skip comment and other line types.
- The quantity still to ship is `quantity - shippedQuantity`. Leave out lines where it's 0.
- **Blank dates come back as `0001-01-01`.** Map them to null.
- Don't rely on `fullyShipped` to select orders; compute outstanding quantities from the lines.

## Shipping an order

Business Central has no "ship only" API action; CRONUS invoices on shipment.

1. For each shipped line, `PATCH salesOrders({id})/salesOrderLines({lineId})` with `shipQuantity` = the quantity shipped (with `If-Match`). Set `shipQuantity` to 0 on lines that aren't in this shipment.
2. `POST salesOrders({id})/Microsoft.NAV.shipAndInvoice`. It returns 204. It posts the shipment and the invoice for the quantities in `shipQuantity`.
3. Read the posted shipment back: `GET salesShipments?$filter=orderNumber eq '{number}'&$orderby=number desc&$top=1`. Its `number` is the shipment number to return to the partner. Shipment numbers come from a number series, so the highest is the newest, even when two shipments post on the same day (`postingDate` is a date, not a time).

- Process one shipment per order at a time: the adapter holds a per-order lock from step 1 through step 3, so the newest shipment is the one it just posted. Shipments for different orders can run in parallel.
- If the adapter can't tell whether step 2 committed (for example, a timeout), don't post again. Re-read the lines: if `shippedQuantity` went up by the shipped quantities, it committed; continue with step 3.
- Before step 1, check that no line's shipped quantity exceeds its outstanding quantity.
- If `partialShipping` is false on the order, reject a shipment that doesn't cover every outstanding line.
- After the last shipment, `quantity - shippedQuantity` is 0 on every item line.

Bound actions such as `shipAndInvoice` can't be discovered through the agent's read-only MCP configuration (allowing them would allow posting), so this section is the reference for them.

## Shipment methods

CRONUS's shipment methods are Incoterms-style terms of delivery: `CFR`, `CIF`, `CIP`, `CPT`, `DAF`, `DDP`, `DDU`, `DEQ`, `DES`, `EXW`, `FAS`, `FCA`, `FOB`, plus `DELIVERY` and `PICKUP`. They describe who pays and owns the goods in transit, **not** how fast to ship. Don't map a partner's carrier service level (standard, expedited, overnight) to them. Use the partner contract's default unless the partner agreement says otherwise, and record the decision in `integration.yaml`.

## Known API gaps

Fields that exist in Business Central tables but that API v2.0 doesn't expose. Never invent an API property for them.

| Table field | Tables | API v2.0 | Impact |
|---|---|---|---|
| `Package Tracking No.` | Sales Header (36), Sales Shipment Header (110) | Not on `salesOrders` or `salesShipments` | Carrier tracking numbers from a 3PL can't be stored through the API. |
| `Shipping Agent Code`, `Shipping Agent Service Code` | Sales Header (36), Sales Shipment Header (110) | Not exposed | The carrier and service can't be stored through the API. |

How to handle a gap: the integration plan flags it and the integration engineer decides, per partner, between:
1. **Drop it for v1.** Accept and validate the data, don't store it in Business Central, and say so in `integration.yaml` and the partner README.
2. **Custom API.** A CRONUS AL extension that publishes a custom API page exposing the field (owned by the Business Central team; about one sprint).

## Errors and throttling

- Business Central errors look like `{"error": {"code": "...", "message": "..."}}`.
- 429 means throttled: back off and honour `Retry-After` (integration-standards.md#retries-and-backoff).
- 412 means the etag is stale: re-read and retry once (integration-standards.md#concurrency).
- Never forward Business Central's error messages to partners.
