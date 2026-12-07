# CRONUS USA Partner Onboarding Runbook

Owner: Partner Onboarding with Integration Engineering · Version 1.3 · How a new partner integration moves from signed contract to live. Fictional sample document.

## Roles

| Role | Responsibility |
|---|---|
| Integration engineer | Owns the adapter code. Approves merges. Decides on escalations. |
| Partner onboarding manager | Owns the partner relationship and the timeline. Watches the board. |
| Partner integration contact | Provides the contract, tests against our endpoint, confirms go-live. |

## Board statuses

Every partner integration is one card on the **Partner Integrations** GitHub Project.

| Status | Meaning | Moves on when |
|---|---|---|
| Intake | Request received, contract attached. | The request is complete. |
| Analysis | Contract and ERP analysed; mappings being planned. | The build plan has no blocking gaps. |
| Building | Adapter code and tests being written and reviewed. | Review passes. |
| In Review | Draft pull request open; CI running. | CI is green. |
| Awaiting Approval | Waiting for the integration engineer to approve the merge. | The engineer approves. |
| Partner Testing | Merged; the partner runs its certification scenarios. | The partner confirms. |
| Live | In production. | |
| Needs Engineer | Escalated; work is paused until the engineer decides. | The engineer decides. |

## Escalation rules

Escalate to the integration engineer (status **Needs Engineer**) when:
1. The plan needs a Business Central field or action that the API doesn't expose (bc-api-playbook.md#known-api-gaps).
2. The contract is ambiguous in a way that affects money, inventory or customer data.
3. CI fails after the build, or the tests disagree with the contract.
4. The review panel can't approve after its maximum number of rounds.

Every escalation states what was found, the options, and a recommendation. The engineer responds within one business day.

## Timeline targets

| Stage | Target |
|---|---|
| Intake to draft pull request | Same business day |
| Escalation response | 1 business day |
| Partner testing window | 5 business days |
| Partner confirmation to Live | 2 business days |

## Message templates

**Ready for partner testing** (to the partner contact):
> Subject: {partner} integration ready for testing
>
> Hello {partner} team, CRONUS USA's endpoint for your {contract title} v{version} is ready for testing at {test base URL}. Your test API key will arrive separately through our secure channel. Please run your certification scenarios ({scenario ids}) by {date} and reply with the results. Known limitations for v1: {limitations or "none"}.

**Escalation** (to the integration engineer):
> Subject: Needs engineer: {partner} integration
>
> {one-sentence summary}. Found: {finding with evidence}. Options: {options}. Recommendation: {recommendation}. Board card: {card link}.

**Go-live** (to the partner contact and onboarding manager):
> Subject: {partner} integration is live
>
> The {partner} integration is live as of {date}. Support contact: Integration Engineering.

## Go-live checklist

- [ ] All certification scenarios passed in partner testing.
- [ ] The production API key was issued through the secure channel; the test key was revoked.
- [ ] The adapter's Business Central app registration uses the partner's dedicated permission set.
- [ ] Known limitations are documented in the partner README and `integration.yaml`.
- [ ] Monitoring alerts are in place for 5xx rates and latency.
