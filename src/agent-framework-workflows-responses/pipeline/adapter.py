"""The CRONUS adapter template, rendered for one partner, and the code checks for generated files.

The template (pipeline/adapter_template/) is the reviewed, deterministic foundation every
partner adapter shares: settings, partner auth, problem details, idempotency, the per-order
lock, the Business Central client and its fake. Builders write only the operation modules on
top of it. The agent never runs any of this code; CI in the integrations repo does.
"""

import ast
import re
import textwrap
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .models import ErpContext

TEMPLATE_DIR = Path(__file__).parent / "adapter_template"
EMPTY_FILES = ("app/__init__.py", "app/routes/__init__.py", "app/erp/__init__.py")


@dataclass(frozen=True)
class ContractFacts:
    base_path: str
    api_key_header: str
    idempotency_header: str


def contract_facts(contract_text: str) -> ContractFacts:
    """Read the facts the template needs from the partner's OpenAPI contract, deterministically."""
    spec = yaml.safe_load(contract_text) or {}
    servers = spec.get("servers") or [{}]
    base_path = urlsplit(servers[0].get("url", "")).path.rstrip("/") or ""
    schemes = (spec.get("components") or {}).get("securitySchemes") or {}
    api_key_header = next(
        (s.get("name") for s in schemes.values() if s.get("type") == "apiKey" and s.get("in") == "header"), "X-Api-Key"
    )
    parameters = (spec.get("components") or {}).get("parameters") or {}
    idempotency_header = next(
        (p.get("name") for p in parameters.values() if p.get("in") == "header" and "idempotency" in p.get("name", "").lower()),
        "Idempotency-Key",
    )
    return ContractFacts(base_path=base_path, api_key_header=api_key_header, idempotency_header=idempotency_header)


def _fields_literal(erp: ErpContext) -> str:
    blocks = []
    for entity in sorted(erp.entities, key=lambda e: e.entity):
        names = ", ".join(f'"{name}"' for name in sorted(set(entity.available_fields)))
        body = textwrap.fill(names, width=104, initial_indent=" " * 8, subsequent_indent=" " * 8)
        blocks.append(f'    "{entity.entity}": frozenset({{\n{body}\n    }}),')
    return "\n".join(blocks)


def render_template(
    *, partner_name: str, partner_slug: str, contract_text: str, contract_file: str, erp: ErpContext
) -> dict[str, str]:
    """Every template file for this partner, keyed by path relative to partners/<slug>/."""
    facts = contract_facts(contract_text)
    tokens = {
        "__PARTNER_NAME__": partner_name,
        "__PARTNER_SLUG__": partner_slug,
        "__BASE_PATH__": facts.base_path,
        "__API_KEY_HEADER__": facts.api_key_header,
        "__IDEMPOTENCY_HEADER__": facts.idempotency_header,
        "__BC_FIELDS__": _fields_literal(erp),
    }
    files: dict[str, str] = {path: "" for path in EMPTY_FILES}
    for source in sorted(TEMPLATE_DIR.rglob("*.tmpl")):
        text = source.read_text(encoding="utf-8")
        for token, value in tokens.items():
            text = text.replace(token, value)
        files[source.relative_to(TEMPLATE_DIR).as_posix().removesuffix(".tmpl")] = text
    files[f"contract/{contract_file}"] = contract_text
    return files


# --------------------------------------------------------------------------- what builders and reviewers are told

TEMPLATE_API = """\
CRONUS adapter template: already written and reviewed. Import from it; don't rewrite or copy it.

app/settings.py   BASE_PATH ("{base_path}"), API_KEY_HEADER ("{api_key_header}"), IDEMPOTENCY_HEADER
                  ("{idempotency_header}"), PARTNER, get_settings() -> Settings (env vars only).
app/auth.py       Middleware, already installed: checks {api_key_header} (constant time, two active keys)
                  BEFORE any parsing or validation and returns a 401 problem; 413 over 256 KB; one structured
                  log line per request; X-Correlation-Id in and out. Routes do NOT handle auth.
app/errors.py     raise ProblemError(status, detail=None, title=None) -> application/problem+json.
                  Installed handlers: body validation errors -> 422; malformed JSON, path, query or header
                  -> 400; BusinessCentralUnavailable -> 503; any other BusinessCentralError -> 502; unknown
                  route -> 404. Never put Business Central messages in a detail.
app/idempotency.py
                  await run_idempotent(request, store, "<operationId>", run) where `async def run() ->
                  Response` does the work and returns a JSONResponse (raise ProblemError for 4xx).
                  Missing {idempotency_header}: 400. Same key + same request: the stored response replayed,
                  no ERP calls. Same key + different request: 422. Same key while running: 409. Stores
                  responses < 500, problems included; 5xx are not stored. Dependency:
                  store: IdempotencyStore = Depends(get_idempotency_store).
app/locks.py      async with order_lock(order_number): serialize work on one order.
Deployment        One replica, by design: the idempotency store's atomic claim and order_lock are the
                  concurrency controls. Partner keys, Business Central and the store are configured by the
                  template's settings; operation modules need no settings of their own.
app/bc_client.py  The BusinessCentral interface (dependency: bc: BusinessCentral = Depends(get_bc)):
                    await bc.list(entity, where={{field: value}}, orderby="field asc, other desc", top=n,
                                  parent=("salesOrders", order_id)) -> list[dict]   # equality filters, AND-ed,
                                  values escaped; follows paging. Nested lines need parent=. Every row
                                  includes "id" and "@odata.etag", as in Business Central.
                    await bc.get(entity, id, parent=None) -> dict   # includes "@odata.etag"
                    await bc.patch(entity, id, changes: dict, etag=record["@odata.etag"], parent=None) -> dict
                    await bc.action("salesOrders", order_id, "shipAndInvoice") -> None
                  Exceptions: BusinessCentralNotFound (404), BusinessCentralPreconditionFailed (412: re-read and
                  retry once), BusinessCentralUncertain (a write may have committed: reconcile, never repeat),
                  BusinessCentralUnavailable (retries exhausted, .attempts), BusinessCentralError (.status).
                  Retries (429/502/503/504, connection errors; backoff with jitter; Retry-After; 4 attempts;
                  10 s budget) happen inside the client. Don't add your own.
app/bc_fake.py    FakeBusinessCentral, used by tests. Rejects any field not in the live API (400), enforces
                  etags (412), and simulates shipAndInvoice (shippedQuantity += shipQuantity, shipQuantity = 0,
                  new salesShipments record numbered S-SHP102001, S-SHP102002, ...). Records every call in
                  fake_bc.calls (Call.method in list|get|patch|action, .entity, .id, .args["changes"|"where"]);
                  fake_bc.writes() lists patch/action calls. fake_bc.fail_with(503) makes every call raise
                  BusinessCentralUnavailable(attempts=4); fake_bc.attempts is then 4.
                  Helpers: fake_bc.order(number) and fake_bc.lines(number) return the stored records;
                  fake_bc.add_order(number, lines=[{{...}}], status="Open", external_document_number="",
                  order_date="2026-12-01", requested_delivery_date="2026-12-15", partial_shipping=True, **fields).
                  Seed (all customer 10000 "Adatum Corporation", ship-to Atlanta GA US, unit PCS):
                  - S-ORD101001 Open, externalDocumentNumber "", partialShipping true, orderDate 2026-12-01.
                    Lines: seq 10000 Item 1896-S "ATHENS Desk" qty 4, shippedQuantity 2; seq 20000 Comment;
                    seq 30000 Item 1900-S "PARIS Guest Chair, black" qty 6, shippedQuantity 0.
                  - S-ORD101005 Open, externalDocumentNumber "Y-3" (a customer reference), 2026-12-02. 1896-S qty 1.
                  - S-ORD101010 Open, "", partialShipping false, requestedDeliveryDate "0001-01-01", 2026-12-03.
                    Line seq 10000 Item 1906-S qty 2.
                  - S-ORD101013 Open, externalDocumentNumber "FAB-2026-000001", 2026-12-04. 1896-S qty 3.
                  - S-ORD101020 Draft, "", 2026-12-05. 1896-S qty 1.
                  The ready filter (status Open, externalDocumentNumber "") returns S-ORD101001 and S-ORD101010.
app/main.py       create_app() includes `router` from every app/routes/*.py under BASE_PATH. Don't edit.
tests/conftest.py Fixtures: client (TestClient, fake ERP and in-memory idempotency store injected), fake_bc,
                  auth_headers ({{API_KEY_HEADER: "test-key-not-secret"}}), idempotency_store.
                  Requests: client.post(f"{{BASE_PATH}}/orders/...", json=..., headers={{**auth_headers,
                  IDEMPOTENCY_HEADER: str(uuid.uuid4())}}). Tests are plain sync functions.

You write, per contract operation <op> (the operationId, in snake_case for file names):
  app/routes/<op>.py   `router = APIRouter()`; Pydantic request/response models with the partner's field names
                       (use Field(alias=...) where the partner name isn't valid snake_case Python, and
                       model_config = ConfigDict(populate_by_name=True)); the route, with paths relative to
                       BASE_PATH, exactly as in the contract. No Business Central field names here.
  app/erp/<op>.py      The operation's Business Central logic: the only place, besides app/bc_client.py, where
                       Business Central entity and field names appear. Plain async functions taking `bc`.
  tests/test_<op>.py   pytest tests named test_<op>_<scenario> (testing-standards.md#required-tests).
"""


def template_api(contract_text: str) -> str:
    facts = contract_facts(contract_text)
    return TEMPLATE_API.format(
        base_path=facts.base_path, api_key_header=facts.api_key_header, idempotency_header=facts.idempotency_header
    )


# --------------------------------------------------------------------------- code checks (static only: never executed)


def snake(operation_id: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", operation_id).lower()


def allowed_paths(operation_ids: list[str]) -> set[str]:
    paths = set()
    for op in operation_ids:
        name = snake(op)
        paths |= {f"app/routes/{name}.py", f"app/erp/{name}.py", f"tests/test_{name}.py"}
    return paths


_SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    # Any identifier *containing* key/secret/token/password, so FABRIKAM_API_KEY = "..." is caught too
    # (a plain \b missed it: there's no word boundary between "_" and "API"), and quoted keys, so
    # {"X-Fabrikam-Api-Key": "..."} is caught as well. Both holes were found by the evals (evals/).
    re.compile(r"(?i)\b\w*(?:api[_-]?key|secret|password|passwd|token)\w*[\"']?\s*[:=]\s*[\"']([^\"'\s]{12,})[\"']"),
    re.compile(r"\bey[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),  # a JWT
    re.compile(r"(?i)AccountKey=[A-Za-z0-9+/=]{20,}"),
]
_FAKE_SECRET = re.compile(r"(?i)not[-_]?secret|test|fake|dummy|example")
# Values that name a secret rather than hold one: header names (X-Fabrikam-Api-Key), env var names
# (PARTNER_API_KEYS), URLs.
_NOT_A_SECRET_VALUE = re.compile(r"^(?:[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+|[A-Z0-9_]+|https?://\S+)$")


def find_secrets(text: str) -> list[str]:
    hits = []
    for pattern in _SECRET_PATTERNS:
        for match in pattern.finditer(text):
            if _FAKE_SECRET.search(match.group(0)):
                continue
            if match.groups() and _NOT_A_SECRET_VALUE.match(match.group(1)):
                continue
            hits.append(match.group(0)[:40])
    return hits


_BC_METHODS = {"list", "get", "patch", "action"}
_CAMEL = re.compile(r"[a-z]+[A-Z][A-Za-z0-9]*")


def _erp_names_used(tree: ast.AST) -> set[str]:
    """Names an erp module uses as Business Central fields.

    Strict for dict keys passed straight to a Business Central call (bc.list(where={...}),
    bc.patch(..., {...})); elsewhere only camelCase names, since the standard keeps local keys
    in snake_case.
    """
    strict: set[str] = set()
    loose: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in _BC_METHODS:
            for arg in [*node.args, *(k.value for k in node.keywords)]:
                if isinstance(arg, ast.Dict):
                    strict |= {k.value for k in arg.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
            for k in node.keywords:
                if k.arg == "orderby" and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str):
                    strict |= {part.split()[0] for part in k.value.value.split(",") if part.strip()}
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            loose.add(node.slice.value)
        elif isinstance(node, ast.Dict):
            loose |= {k.value for k in node.keys if isinstance(k, ast.Constant) and isinstance(k.value, str)}
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                loose.add(node.args[0].value)
    return {n for n in strict if re.fullmatch(r"[a-z][A-Za-z0-9]*", n)} | {n for n in loose if _CAMEL.fullmatch(n)}


def check_files(files: dict[str, str], operation_ids: list[str], erp: ErpContext) -> list[str]:
    """Static checks on one package's generated files. Returns problems, one line each."""
    problems: list[str] = []
    allowed = allowed_paths(operation_ids)
    live = {name for e in erp.entities for name in e.available_fields} | {e.entity for e in erp.entities}
    for path, text in files.items():
        if path not in allowed:
            problems.append(f"{path}: not one of this package's files ({', '.join(sorted(allowed))}).")
            continue
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as error:
            problems.append(f"{path}: syntax error on line {error.lineno}: {error.msg}.")
            continue
        for secret in find_secrets(text):
            problems.append(f"{path}: looks like a hard-coded secret ({secret}...).")
        if path.startswith("app/erp/"):
            # Words that are clearly not fields: parent tuples, actions and common local keys.
            ignore = {"shipAndInvoice"}
            invented = sorted(_erp_names_used(tree) - live - ignore)
            if invented:
                problems.append(
                    f"{path}: uses names that aren't Business Central API v2.0 fields: {', '.join(invented)}. "
                    "If they're local dict keys, rename them in snake_case."
                )
    for path in sorted(allowed - set(files)):
        problems.append(f"{path}: missing.")
    return problems


# --------------------------------------------------------------------------- the whole pull request

PARTNER_CI = """\
# CRONUS partner CI (testing-standards.md#ci-pipeline). Generated by the ERP Integrator.
name: partner-ci
on:
  pull_request:  # every PR, so required checks never wait on a skipped run
  push:
    branches: [main]
permissions:
  contents: read
  pull-requests: read  # gitleaks-action lists the PR's commits
jobs:
  pytest:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.13"
      - name: Test every partner adapter (pytest, coverage >= 85%)
        run: |
          for dir in partners/*/; do
            [ -f "$dir/requirements.txt" ] || continue
            echo "::group::$dir"
            python -m venv "$dir/.venv"
            "$dir/.venv/bin/pip" install -q -r "$dir/requirements.txt"
            (cd "$dir" && .venv/bin/python -m pytest -q) || exit 1
            echo "::endgroup::"
          done
  gitleaks:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - uses: gitleaks/gitleaks-action@v2
        env:
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          GITLEAKS_ENABLE_COMMENTS: false  # read-only token; findings go to the job summary
"""


def integration_yaml(request, contract, plan, verdict, workflow: str, facts: ContractFacts) -> str:  # noqa: ANN001
    """integration.yaml: mappings, gaps, decisions and the review record (integration-standards.md#project-layout)."""
    packages = {op: p.id for p in plan.packages for op in p.operation_ids}
    doc = {
        "partner": request.partner_name,
        "slug": request.partner_slug,
        "type": request.partner_type,
        "owner": "CRONUS USA integration engineering",
        "partner_contact": request.partner_contact,
        "contract": {"file": f"contract/{request.contract_file}", "title": contract.title, "version": contract.version},
        "direction": contract.direction,
        "base_path": facts.base_path,
        "auth": {"header": facts.api_key_header, "keys": "PARTNER_API_KEYS (two active keys during rotation)"},
        "operations": [
            {"id": op.operation_id, "method": op.method, "path": op.path, "package": packages.get(op.operation_id)}
            for op in contract.operations
        ],
        "mappings": [
            {
                "operation": m.operation_id,
                "partner_field": m.partner_field,
                "direction": m.direction,
                "business_central": f"{m.erp_entity}.{m.erp_field}" if m.erp_field else None,
                **({"transform": m.transform} if m.transform else {}),
            }
            for m in plan.mappings
        ],
        "gaps": [
            {
                "description": g.description,
                "blocking": g.blocking,
                "options": g.options,
                "recommendation": g.recommendation,
                "decision": g.decision or None,
                "standards": g.citations,
            }
            for g in plan.gaps
        ],
        "open_questions": plan.open_questions,
        "review": {
            "panel_verdict": verdict.verdict,
            "rounds": verdict.rounds,
            "blocking_findings": sum(1 for n in verdict.transcript for f in n.findings if f.blocking),
        },
        "standards": plan.citations,
        "generated_by": f"ERP Integrator ({workflow})",
        "milestones": request.milestones,
    }
    return "# Generated by the ERP Integrator. The engineer owns this file after merge.\n" + yaml.safe_dump(
        doc, sort_keys=False, allow_unicode=True, width=110
    )


def readme(request, contract, plan, verdict, facts: ContractFacts) -> str:  # noqa: ANN001
    ops = "\n".join(f"| `{op.method} {facts.base_path}{op.path}` | `{op.operation_id}` | {op.purpose} |" for op in contract.operations)
    limits = "\n".join(
        f"- {g.description} "
        + (f"**Decision:** {g.decision}" if g.decision else f"**Not yet decided.** Recommendation: {g.recommendation}")
        for g in plan.gaps
    ) or "- None."
    questions = "\n".join(f"- {q}" for q in plan.open_questions) or "- None."
    certification = "\n".join(f"- {c}" for c in contract.certification) or "- See the contract."
    findings = sum(1 for n in verdict.transcript for f in n.findings if f.blocking)
    return f"""# {request.partner_name} adapter

CRONUS USA's integration for {request.partner_name} ({request.partner_type}): {request.goal}

Built by the ERP Integrator on the CRONUS adapter template, from `{contract.title}` v{contract.version}
(`contract/{request.contract_file}`). The review panel's verdict: **{verdict.verdict}** after {verdict.rounds}
round(s), {findings} blocking finding(s) raised and addressed in review. Mappings, gaps and decisions are in
[`integration.yaml`](integration.yaml).

## Endpoints

{request.partner_name} calls these; every request needs the `{facts.api_key_header}` header, and every `POST`
needs `{facts.idempotency_header}`.

| Endpoint | Operation | Purpose |
|---|---|---|
{ops}

Errors are RFC 9457 problem details (`application/problem+json`).

## Configuration

Environment variables only (`app/settings.py`); secrets come from Key Vault through the managed identity.

| Variable | What |
|---|---|
| `PARTNER_API_KEYS` | The partner's active API keys, comma-separated (two during a rotation) |
| `BC_TENANT_ID`, `BC_ENVIRONMENT`, `BC_COMPANY_ID` | The Business Central environment |
| `IDEMPOTENCY_TABLE_URL` | Azure Table for idempotency records (in-memory if unset: local runs only) |
| `BC_MODE` | `http` (default) or `fake` for local runs against the in-memory Business Central |

## Run and test locally

```
pip install -r requirements.txt
pytest                       # uses the fake Business Central; coverage must stay >= 85%
BC_MODE=fake PARTNER_API_KEYS=test-key-not-secret uvicorn app.main:app
```

## Partner certification

{request.partner_name} runs these against the test endpoint, with separately issued test keys:

{certification}

## Known limitations and decisions

{limits}

## Open questions

{questions}
"""


def assemble_adapter(*, request, contract, contract_text: str, erp: ErpContext, plan, verdict, workflow: str) -> dict[str, str]:  # noqa: ANN001
    """Every file of the pull request, keyed by repository path. Only partners/<slug>/: CI lives in
    the repo (repo_bootstrap) and the agent's token can't change it."""
    facts = contract_facts(contract_text)
    root = f"partners/{request.partner_slug}"
    files = render_template(
        partner_name=request.partner_name,
        partner_slug=request.partner_slug,
        contract_text=contract_text,
        contract_file=request.contract_file,
        erp=erp,
    )
    for artifact in verdict.artifacts:
        files.update({f.path: f.content for f in artifact.files})
    files["integration.yaml"] = integration_yaml(request, contract, plan, verdict, workflow, facts)
    files["README.md"] = readme(request, contract, plan, verdict, facts)
    return {f"{root}/{path}": text for path, text in files.items()}


REPO_README = """# cronus-integrations

CRONUS USA, Inc.'s partner integrations (fictional; Business Central demo company). One folder per
partner under `partners/`, each built by the ERP Integrator on the CRONUS adapter template, reviewed by
its review panel, and merged only after an integration engineer approves.

CI (`.github/workflows/partner-ci.yml`) runs on every pull request: pytest with coverage (at least 85%)
for every partner, and a gitleaks secret scan. The agent's token can write partner code and pull
requests, but not workflows, so it can't change its own CI.
"""


def repo_bootstrap() -> dict[str, str]:
    """The integrations repo's one-time setup, committed by a person, not the agent."""
    return {"README.md": REPO_README, ".github/workflows/partner-ci.yml": PARTNER_CI}
