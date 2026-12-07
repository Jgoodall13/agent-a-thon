# CRONUS USA Integration Testing Standards

Owner: Integration Engineering · Version 2.0 · What every partner adapter must test before it merges. Fictional sample document.

## Principles

- Tests never call a real Business Central environment, a real partner, or the internet.
- Every behaviour the partner contract describes has a test, including the error cases.
- CI runs the tests. Nothing is merged on a red build.

## Required tests

Every endpoint needs at least these tests, named `test_<operation>_<scenario>`:

| Scenario | Expectation |
|---|---|
| Happy path | The contract's success status and body; the expected Business Central calls were made. |
| Missing or wrong credentials | 401 problem body; Business Central not called. |
| Invalid body | 422 problem body; Business Central not called. |
| Unknown record | 404 problem body. |
| State conflict | 409 problem body; nothing written. |
| Idempotent replay (state-changing endpoints) | The same key returns the identical response, and Business Central is written once. |
| Same key, different body | 422. |
| Business Central unavailable | 503 after retries, with the retry count asserted. |

Endpoint-specific scenarios from the contract are required too. For a 3PL adapter that means at least:
- Acknowledging an order that already carries a different reference returns 409 and leaves the stored value unchanged (bc-api-playbook.md#external-document-no).
- A partial shipment followed by the rest of the order (bc-api-playbook.md#shipping-an-order).
- A shipped quantity above the outstanding quantity returns 409.

## Business Central fake

- `bc_client.py` exposes an interface; tests inject `FakeBusinessCentral`, an in-memory implementation, through FastAPI's `dependency_overrides`.
- The fake records every call so tests can assert on writes, such as "`externalDocumentNumber` was patched exactly once".
- The fake enforces the same rules as the real API where tests depend on them: etags on `PATCH`, and 400 on an unknown property.
- No `respx`/`httpx` mocking of Business Central URLs in endpoint tests; that belongs in `bc_client` unit tests only.

## Fixtures

- Fictional data only. Use CRONUS demo-style numbers (`S-ORD101001`, customer `10000`, item `1896-S`) and the partner's documented ID formats (for Fabrikam: `FAB-2026-000001`, `FSH-2026-000001`).
- No real tenant IDs, URLs, keys or personal data in fixtures. Credentials are obviously fake (`test-key-not-secret`).

## Contract conformance

CI runs Schemathesis against the app (with the fake Business Central) using the partner's OpenAPI contract:

```
schemathesis run partners/<partner-slug>/contract/<partner-slug>.openapi.yaml --app=app.main:app --checks all
```

Responses must match the contract's status codes and schemas, including problem bodies.

## Coverage

At least 85% line coverage on `app/`, measured with `pytest --cov=app`. Coverage below the bar fails CI.

## CI pipeline

`.github/workflows/partner-ci.yml` runs on every pull request, and all three checks are required:
1. `pytest` with coverage.
2. Schemathesis contract conformance.
3. gitleaks secret scan (security-checklist.md#secrets).
