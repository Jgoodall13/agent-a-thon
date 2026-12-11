# ERP Integrator demo video: narration

Voice: en-US-AndrewMultilingualNeural (Azure AI Speech)

## Slide 1

This is ERP Integrator. When a new logistics partner signs on, an engineer spends days turning their API contract into a Business Central integration. ERP Integrator does it in under ten minutes: a multi-agent workflow built with Microsoft Agent Framework, hosted in Microsoft Foundry, with the engineer in charge.

## Slide 2

Eleven nodes, four orchestration patterns. Two analysts work in parallel, and the ERP analyst reads Business Central's live schema through a read-only MCP toolbox. The planner grounds every mapping in a Foundry IQ knowledge base. Three builders write the code, and a group-chat panel reviews it. GitHub sits behind a separate write toolbox.

## Slide 3

Here's a real run on the hosted agent. We paste Fabrikam Logistics' onboarding request. In under two minutes, the agents cover all three operations, verify forty fields against live Business Central, and find one real gap: there's no field for carrier tracking. The agent doesn't invent one. It cites the runbook and asks.

## Slide 4

The engineer approves. Three builders write eighteen hundred lines and thirty-nine tests. The review panel argues for three rounds, and the standards reviewer won't sign off on code that depends on a Business Central API nobody has built yet. So the panel rejects it.

## Slide 5

The publisher still opens an issue and a draft pull request, with the full review record, and the project board updates itself.

## Slide 6

CI fails one test, and the merge card recommends reject. We approved anyway, to test the guardrail. GitHub's branch ruleset refused the red build, and the agent put the pull request back to draft. A human decides, and the guardrails hold.

## Slide 7

Evaluation runs in three layers. Deterministic gates run in GitHub Actions on every push. Ground truth on three partners passes every gate, even with a hidden prompt injection. And Foundry's evaluators score groundedness, relevance, task adherence and safety.

## Slide 8

Every hosted turn is traced in Foundry: every node, model call and tool call. The traces showed the review panel uses two-thirds of the tokens. That's our next optimisation.

## Slide 9

It started as Foundry's workflow template, and grew one real node at a time. ERP Integrator: contract in, reviewed and tested pull request out, engineer in charge.
