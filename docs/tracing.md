# Tracing

The web app sends OpenTelemetry traces to Application Insights, which stores them in the
environment's Log Analytics workspace (`log-<prefix>-<env>`). The chat page shows the
**Conversation ID** that ties them together.

## Find a conversation

In the Azure portal, open the workspace `log-<prefix>-<env>`, select **Logs**, choose KQL mode and
run this query with the ID from the chat page:

```kusto
union AppRequests, AppDependencies
| where tostring(Properties["conversation.id"]) == "<conversation ID>"
| project TimeGenerated, Name, DurationMs, Success, Properties
| order by TimeGenerated asc
```

New traces can take a few minutes to appear.

## What each row is

| Name | What happened | Useful properties |
|---|---|---|
| `chat send`, `chat confirm`, `chat cancel`, `chat edit` | One request from the chat page. `DurationMs` is what the user waited. | `chat.action`, `http.response.status_code` |
| `agent.respond` | One call to the agent: the model and its knowledge and ticket lookups. | `gen_ai.agent.name`, `gen_ai.agent.version`, `gen_ai.response.id`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `approvals.approved`, `approvals.rejected` |
| `tool <name>` | A tool call that the agent made during that response | `mcp.server_label`, `tool.failed`, `retrieval.source_ids` (knowledge base only, a JSON list of `container/file`) |
| `approval_request <name>` | The agent asked to create a ticket, and the chat showed the confirmation card | `mcp.server_label` |
| `ticket <name>` | The ticket guard handled a call. `DurationMs` includes the call to Zammad. | `tool.outcome` (`ok`, `refused` or `failed`), `error.type`, `ticket.number` of a new ticket |

A failed step has `Success == false`, an `error.type` and, when there is one, an `error.code` or
HTTP status.

To list the documents that a conversation retrieved:

```kusto
AppDependencies
| where tostring(Properties["conversation.id"]) == "<conversation ID>"
| mv-expand source = todynamic(tostring(Properties["retrieval.source_ids"])) to typeof(string)
| where isnotempty(source)
| distinct source
```

Agent Service reports no timing for the steps inside a response, so `tool` and `approval_request`
rows have no duration of their own. Retrieval time is part of `agent.respond`.

## What is never recorded

These apply to the web app's traces, the only ones this repo sends. Foundry's own are covered
[below](#foundry-traces).

- Questions, answers, ticket titles and descriptions, tool arguments and tool results.
- Tokens, the ticket assertion, sign-in codes, request URLs and headers.
- Who the user is.
- Exception messages and stack traces, which can carry any of the above.

Nothing is instrumented automatically: the app writes each span and attribute itself, in
[`src/app/tracing.py`](../src/app/tracing.py). Tests plant marker strings in questions, answers,
tickets, tokens and errors, and fail if one reaches a span.

## Foundry traces

Application Insights is deliberately **not** connected to the Foundry project, so the portal's
**Traces** tab stays empty. Once it's connected, Agent Service records traces of its own, whatever
this app does. In a test of this agent with marker strings:

- Questions, answers, tool definitions, tool arguments and tool results, including retrieved
  passages, were recorded, in the `AppGenAIContent` table and in `gen_ai.*` properties of
  `AppDependencies`.
- The search token and the ticket assertion that the app passes to the agent were not. Check again
  after changes to Agent Service or the agent.

Connecting it can't meet the rule that message content isn't captured, so don't, even if the portal
offers to. If it's already connected, delete the Application Insights connection in the project's
connected resources. This keeps the Application Insights resource and the web app's traces. That's
also the answer when the tab warns that an instrumentation key with local authentication off isn't
supported: don't switch the connection to the project's managed identity or turn local
authentication on. If the project's identity was given **Monitoring Metrics Publisher** for the
connection, remove that role too.

Every deployment checks this after the smoke test:
[`scripts/check_traces.py`](../scripts/check_traces.py) fails if the project is connected to any
Application Insights. It then asks the agent one question and fails if anything but the web app
wrote a trace. Foundry Agent Service still stores conversation history as part of the service.

## Who can read traces

The workspace requires workspace permissions, so give developers
[Log Analytics Reader](https://learn.microsoft.com/en-us/azure/azure-monitor/logs/manage-access) on
the workspace. Anyone with **Reader** or higher on the environment's resource group or the
subscription can read traces too, so limit those roles. The web app's identity can only send data,
and local (key) authentication is off.

## Retention

Traces are deleted after 30 days. To keep them longer, run bootstrap with `-LogRetentionDays`
(`--log-retention-days`), 30 to 730, then run the Deploy workflow. Pass it on every later bootstrap
run too, or the retention returns to 30 days.
