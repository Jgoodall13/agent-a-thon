# CRONUS USA Integration Security Checklist

Owner: Integration Engineering with IT Security · Version 2.1 · Every item must pass before a partner integration is merged. Fictional sample document.

## Partner authentication

- Authenticate every request before doing anything else, including validation.
- API keys: compare with `hmac.compare_digest`, never `==`.
- Support two active keys per partner so keys can rotate without downtime.
- Keys are stored as secrets (see [Secrets](#secrets)), never in code, config files or tests.
- A failed check returns 401 with a problem body that doesn't say which part was wrong.

## Secrets

- No secrets in source, tests, fixtures, examples, logs or error messages. That includes API keys, client secrets, connection strings and tokens.
- Runtime secrets come from Azure Key Vault through the app's managed identity, exposed to the app as environment variables.
- Tests use obviously fake values (`test-key-not-secret`).
- CI runs gitleaks on every pull request; a finding blocks the merge.

## Business Central access

- The adapter calls Business Central as its own Entra app registration (client credentials), registered on Business Central's **Microsoft Entra Applications** page.
- Least privilege: the app gets a dedicated permission set (for 3PL adapters, `CRONUS 3PL ADAPTER`: read sales orders, lines, shipments, customers and items; modify sales order headers and lines; post sales orders). Never `SUPER`.
- One app registration per partner adapter, so access can be revoked per partner.
- The adapter only touches the entities its `integration.yaml` lists.

## Input validation

- Validate every request body with Pydantic models that mirror the partner contract: types, required fields, enums, patterns and maximum lengths.
- Validate path parameters against the contract's pattern before using them in a Business Central filter.
- Never build OData filters by string concatenation with unvalidated input; escape single quotes (`'` becomes `''`).
- Reject bodies over 256 KB.
- Ignore unknown fields if the partner contract asks for forward compatibility; otherwise reject them.

## Personal data

- Ship-to names, addresses, phone numbers and emails are personal data.
- Don't log them, don't put them in error messages, and don't copy them into tracking systems.
- Return them only on endpoints the partner contract defines.

## Transport

HTTPS only, TLS 1.2 or later. The adapter sits behind the CRONUS API gateway, which terminates TLS and enforces per-partner rate limits (default 60 requests per minute).

## Review gates

A security reviewer signs off when all of these hold:
1. Every route authenticates first.
2. No secret appears anywhere in the change.
3. Every state-changing route enforces idempotency (integration-standards.md#idempotency).
4. All input is validated against the contract, with maximum lengths.
5. No personal data is logged.
6. Business Central is called only through `bc_client.py`, with the adapter's own credentials.
