"""Business metrics on the per-node spans.

Agent Framework already traces every node (`executor.process <node>`), every model call (`chat`,
with token usage) and every tool call (`execute_tool`). Hosted, the agent server exports them to
the project's Application Insights. `record()` adds what those spans can't know, as `erp_integrator.*`
attributes on the current node's span (customDimensions in App Insights): how many gaps blocked,
how many invented fields the verifier dropped, review rounds, the CI result. The queries that turn
them into rates are in docs/observability.md.

Telemetry never breaks the workflow: any error here is swallowed.
"""

from opentelemetry import trace

PREFIX = "erp_integrator."


def record(**attributes: object) -> None:
    try:
        span = trace.get_current_span()
        if not span.is_recording():
            return
        for key, value in attributes.items():
            if value is None:
                continue
            if isinstance(value, (list, tuple, set)):
                value = [str(v) for v in value]
            elif not isinstance(value, (bool, int, float, str)):
                value = str(value)
            span.set_attribute(PREFIX + key, value)
    except Exception:  # noqa: BLE001, S110 - observability must not stop an onboarding
        pass
