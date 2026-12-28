# Rules for this repository

An IT support agent on Microsoft Foundry that readers fork and deploy to their own Azure
subscription with GitHub Actions. The design is in [docs/PLAN.md](../docs/PLAN.md).

## Always

- This repository is public. Never commit real values (subscription, tenant or client IDs,
  resource names from a real environment, URLs, tokens, email addresses or document content),
  including in docs, examples, tests or logs. Use placeholders.
- A fork must deploy by setting variables and secrets only, without code changes.
- Check current Microsoft Learn documentation before using a Foundry, Foundry IQ or Azure AI
  Search API. Don't rely on memory for API versions. Pin versions and list every preview feature
  in the README.
- If something is blocked or unsupported, say so. Never fake a result, stub a feature silently or
  weaken a security requirement.
- Ask the maintainer before creating a public repository or an Entra app registration, granting
  admin consent, creating users or groups, or changing an existing storage account.

## Security requirements

- Microsoft Entra sign-in, single tenant; managed identities between services; no account keys;
  least-privilege roles.
- Every knowledge retrieval carries the signed-in user's token in
  `x-ms-query-source-authorization`. Fail closed: refuse the request if the token is missing or
  invalid, because permission-enabled sources return unfiltered results without it.
- The agent reaches the knowledge base through its MCP endpoint with only
  `knowledge_base_retrieve` allowed.
- Storage with hierarchical namespace uses user and group ACLs. Standard Blob storage supports only
  container-level `rbacScope`, so use one container per audience.
- Zammad: discover tool names and schemas with `tools/list`. Store the token as the
  `Authorization` header of a Foundry project connection, and keep it out of Bicep outputs and logs.
  `allowed_tools` lists only ticket lookup and creation and is never empty. Creation uses
  `require_approval: always`.
- Trusted code, not agent instructions, ensures users see only their own tickets and that the
  requester is the signed-in user.
- Tracing uses OpenTelemetry into Application Insights with a retention period and restricted
  access. Record tool calls, retrieved source IDs, latency, token usage and agent version. Never
  log tokens. Message content capture is off by default.

## Behavior to keep

- A knowledge-based answer includes a working link to its source. If nothing relevant is found,
  the agent says so and offers to create a ticket.
- A ticket is created only after the user confirms title, description, priority and requester
  (Confirm, Edit, Cancel). Editing needs a new confirmation; a double click creates one ticket.
- Evaluations never create real tickets. Generated questions stay `needs_review` until a person
  approves them. Promotion is blocked if groundedness or citation accuracy is below the threshold
  (85% by default) or any restricted content leaks.
- Out of scope: Teams, multiple agents, and updating or deleting tickets.

## Infrastructure and delivery

- Modular Bicep with one parameter file per environment (`test`, `prod`). Use an idempotent script
  only for data-plane objects that have no Bicep resource type, and document why.
- GitHub Actions signs in to Azure with OIDC, with no client secret. Pin actions to commit SHAs,
  set minimal `permissions`, give pull requests from forks no Azure access and don't use
  `pull_request_target`.
- Destroy removes only resources this repository created, after typed confirmation. It never
  deletes an existing storage account.

## Checks

```sh
pip install -r requirements-dev.txt
ruff check .
ruff format --check .
python -m pytest -q
shellcheck scripts/bootstrap.sh
az bicep build --file infra/<file>.bicep --stdout
```

`bicep build` doesn't catch every template error; validate infrastructure changes with
`az deployment ... what-if` as well.
