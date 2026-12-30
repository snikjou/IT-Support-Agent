"""OpenTelemetry traces for Application Insights: metadata only, never message content or tokens.

Nothing is instrumented automatically. Every span and attribute is written here or by the caller on
purpose, so request bodies, URLs (which carry sign-in codes), headers, ticket text, answers and
exception messages can't reach a trace.
"""

import json
import os
from collections.abc import Mapping
from contextlib import contextmanager

from azure.identity import ManagedIdentityCredential
from azure.monitor.opentelemetry.exporter import AzureMonitorTraceExporter
from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

CONNECTION_SETTING = "APPLICATIONINSIGHTS_CONNECTION_STRING"
KNOWLEDGE_SERVER = "knowledge-base"
SERVICE_NAME = "it-support-web"
# The exporter's own usage reporting and remote configuration, which this app doesn't need.
EXPORTER_EXTRAS = (
    "APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL",
    "APPLICATIONINSIGHTS_SDKSTATS_DISABLED",
    "APPLICATIONINSIGHTS_CONTROLPLANE_DISABLED",
    "APPLICATIONINSIGHTS_OPENTELEMETRY_RESOURCE_METRIC_DISABLED",
)

_tracer: trace.Tracer = trace.NoOpTracer()


def use(provider: trace.TracerProvider) -> None:
    global _tracer
    _tracer = provider.get_tracer("it-support")


def configure(env: Mapping[str, str]) -> None:
    """Exports to Application Insights with the web app's managed identity, if it's configured."""
    if not env.get(CONNECTION_SETTING):
        return
    for name in EXPORTER_EXTRAS:
        os.environ.setdefault(name, "true")
    exporter = AzureMonitorTraceExporter(
        connection_string=env[CONNECTION_SETTING],
        credential=ManagedIdentityCredential(client_id=env["AZURE_CLIENT_ID"]),
    )
    provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
    provider.add_span_processor(BatchSpanProcessor(exporter))
    use(provider)


@contextmanager
def span(name: str, attributes: dict | None = None, kind: SpanKind = SpanKind.INTERNAL):
    """A span that records an exception's type and status, but never its message."""
    with _tracer.start_as_current_span(
        name,
        kind=kind,
        attributes=attributes,
        record_exception=False,
        set_status_on_exception=False,
    ) as current:
        try:
            yield current
        except Exception as error:
            current.set_attribute("error.type", type(error).__name__)
            status = getattr(error, "status_code", None) or getattr(error, "status", None)
            if status:
                current.set_attribute("http.response.status_code", status)
            if code := getattr(error, "code", None):
                current.set_attribute("error.code", str(code))
            current.set_status(Status(StatusCode.ERROR))
            raise


def record_response(current, response: dict, conversation_id: str, documents) -> None:
    """Adds an agent response's version, token usage and steps to the current call's span."""
    agent = response.get("agent_reference") or {}
    usage = response.get("usage") or {}
    facts = {
        "gen_ai.response.id": response.get("id"),
        "gen_ai.response.model": response.get("model"),
        "gen_ai.agent.name": agent.get("name"),
        "gen_ai.agent.version": agent.get("version"),
        "gen_ai.usage.input_tokens": usage.get("input_tokens"),
        "gen_ai.usage.output_tokens": usage.get("output_tokens"),
    }
    current.set_attributes({name: value for name, value in facts.items() if value is not None})
    # Agent Service reports no timing per step, so these spans carry facts, not durations.
    for item in response.get("output", []):
        kind = item.get("type")
        if kind not in ("mcp_call", "mcp_approval_request"):
            continue
        attributes = {
            "conversation.id": conversation_id,
            "gen_ai.tool.name": str(item.get("name")),
            "mcp.server_label": str(item.get("server_label")),
        }
        if kind == "mcp_call":
            attributes["tool.failed"] = bool(item.get("error"))
            if item.get("server_label") == KNOWLEDGE_SERVER:
                found = documents.retrieved(item.get("output") or "")
                # JSON, because the exporter writes a list as Python text that KQL can't parse.
                attributes["retrieval.source_ids"] = json.dumps([f"{c}/{n}" for c, n in found])
        prefix = "tool" if kind == "mcp_call" else "approval_request"
        with span(f"{prefix} {item.get('name')}", attributes):
            pass
