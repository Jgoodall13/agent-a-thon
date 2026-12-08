# CRONUS USA Integration Standards

Owner: Integration Engineering · Version 3.2 · Applies to every partner integration in `cronus-integrations`. Fictional sample document.

## Scope

These standards cover the integration adapters CRONUS USA hosts for partners: small HTTP services that a partner (a 3PL, a marketplace, a carrier) calls, and that read from and write to Business Central. Each adapter implements one partner contract. Where a partner contract and these standards disagree, the contract wins on the wire format and these standards win on everything behind it.

## Project layout

One folder per partner, named with the partner's kebab-case slug:

```
partners/<partner-slug>/
  contract/<partner-slug>.openapi.yaml   the partner's contract, unmodified
  app/main.py                            FastAPI app and routes
  app/bc_client.py                       the only module that calls Business Central
  app/models.py                          Pydantic models for the partner's payloads
  app/auth.py                            partner authentication
  app/settings.py                        configuration from environment variables
  tests/                                 pytest suites (see testing-standards.md)
  integration.yaml                       field mappings, gaps, decisions, owner
  README.md                              endpoints, auth, how the partner tests
```

Routes, request and response models must match the partner contract exactly: same paths, same field names, same status codes.

## Naming

- Python: `snake_case` for modules, functions and variables; `PascalCase` for classes.
- Pydantic models use the partner's field names as aliases (`Field(alias="fabrikamOrderId")`) so the wire format stays exact.
- Business Central field names appear only in `bc_client.py`.

## Idempotency

Every state-changing endpoint (`POST`, `PUT`, `PATCH`, `DELETE`) must be idempotent.

- Require the partner's idempotency header (usually `Idempotency-Key`). Missing it is a 400.
- Store each key with a hash of the request body and the response, for at least 24 hours.
- Same key, same body: return the stored response without calling Business Central again.
- Same key, different body: 422.
- The store is an interface (`IdempotencyStore`) with an in-memory implementation for tests and a durable one (Azure Table Storage) in production.

Business-level idempotency is separate and also required: for example, acknowledging an order twice with the same partner ID is a no-op even with a new key.

## Partner data with no Business Central field

Partner contracts often send data that CRONUS doesn't keep in Business Central at all: the partner's warehouse codes, its own timestamps, its own shipment or package IDs. That is **not a gap**. A gap is data Business Central keeps in a table field that the API doesn't expose (bc-api-playbook.md#known-api-gaps), and only gaps go to the integration engineer.

- Validate it as the contract requires, and log it with the request (see [Logging](#logging)).
- Don't store it in Business Central, and never repurpose another field to hold it.
- Use it where the adapter needs it. For example, the partner's shipment ID is the business-level idempotency key for shipment confirmations: a second confirmation with the same ID returns the first result.
- List it under `informational` in `integration.yaml`, so the partner can see what we accept but don't keep.

## Retries and backoff

Calls from the adapter to Business Central:
- Retry on 429, 502, 503, 504 and connection errors. Never retry other 4xx.
- Exponential backoff with full jitter, starting at 0.5 s, at most 4 attempts.
- Honour `Retry-After` when Business Central sends it.
- Keep the total time under the partner's latency budget (Fabrikam: 10 s). If the budget runs out, return 503 so the partner retries with the same idempotency key.

## Concurrency

Business Central uses optimistic concurrency. Every `PATCH` must send `If-Match` with the record's `@odata.etag`. On 412, re-read the record, re-apply the change if it still makes sense, and retry once.

## Error contract

Errors returned to the partner use RFC 9457 problem details (`application/problem+json`) unless the partner contract says otherwise.

| Situation | Status |
|---|---|
| Missing or bad credentials | 401 |
| Malformed request, missing idempotency key | 400 |
| Body fails validation | 422 |
| Unknown order or record | 404 |
| Conflicts with the record's state | 409 |
| Business Central unavailable after retries | 503 |
| Unexpected Business Central error | 502 |

Never pass Business Central error messages through to the partner; log them and return a generic `detail`.

## Logging

- Structured JSON logs, one line per request: method, route, status, latency, partner, correlation ID.
- Accept `X-Correlation-Id` from the partner, or generate one, and send it on to Business Central as `request-id`.
- Log Business Central's response `request-id` on errors.
- Never log secrets, API keys, tokens, or personal data (names, addresses, phone numbers, emails).

## Configuration

All configuration comes from environment variables, read in `app/settings.py`. Nothing environment-specific is hard-coded: not the tenant, environment, company, Business Central URLs, or keys. Secrets come from Key Vault (see security-checklist.md).

## Versioning

The URL path carries the partner contract's major version (`/fabrikam/v1`). A breaking change from the partner means a new major version served side by side until the partner has moved over.

## Dependencies

Python 3.12+, FastAPI, httpx (async), Pydantic v2, pytest. Pin exact versions in `requirements.txt`. No other HTTP clients.
