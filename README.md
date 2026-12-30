# IT-Support-Agent
This repository contains the code for the IT support agent, the running example in my book on Forward Deployed Engineering (Packt). The agent helps employees resolve common IT issues in a portal chat. It answers questions with a link to the source and creates a ticket only after the user confirms the details.

> **Status:** in the author's subscription, deployment to test, the permission tests, the
> evaluation, a rollback of test and a teardown dry run have run. Production deployment and an
> actual teardown haven't been run there yet. The design is in [docs/PLAN.md](docs/PLAN.md).

## Target architecture

```mermaid
flowchart LR
  U[Browser] -->|Entra sign-in| W[Container App<br/>web chat + backend]
  W -->|managed identity + user search token| A[Foundry Agent Service<br/>one agent]
  A --> K[Foundry IQ knowledge base<br/>knowledge_base_retrieve only]
  K --> S[(Azure AI Search)]
  S -.-> B[(Blob containers<br/>one per audience)]
  A --> G[Ticket guard<br/>in the Container App]
  G --> M[Zammad MCP server<br/>internal Container App]
  M --> Z[(Your Zammad)]
  W -->|metadata-only traces| AI[(Application Insights)]
```

## Prerequisites

- An Azure subscription, and an Entra ID tenant that you can administer.
- A fork of this repository that you administer.
- [Azure CLI](https://learn.microsoft.com/en-us/cli/azure/install-azure-cli),
  [GitHub CLI](https://cli.github.com/) and Git.
- PowerShell (Windows PowerShell 5.1 or PowerShell 7) or Bash.

### Permissions for the person running bootstrap

| Where | Needed |
|---|---|
| Azure subscription | Owner, or Contributor plus User Access Administrator |
| Entra ID | Cloud Application Administrator or Application Administrator, and permission to create security groups |
| GitHub | Admin on your fork |
| Existing storage account (optional) | Owner or User Access Administrator on the account |

Assigning groups to an app needs Microsoft Entra ID P1. Without it, use `-SkipGroupAssignment`
(`--skip-group-assignment`) and assign users to the apps yourself.

### Region and model quota

The deployment is tested in East US. If it lacks capacity, try West US 3, Central US or Sweden
Central, after checking [AI Search region
support](https://learn.microsoft.com/en-us/azure/search/search-region-support). Test and production
each deploy these models as Global Standard, so inference may run outside your region:

| Model | Quota per environment |
|---|---|
| `gpt-5.4-mini`, version `2026-03-17` | 100,000 tokens per minute (`CHAT_CAPACITY`) |
| `text-embedding-3-large`, version `1` | 30,000 tokens per minute |

Check that you have room for both environments (limits are in thousands of tokens per minute):

```sh
az cognitiveservices usage list --location <region> --query "[?name.value=='OpenAI.GlobalStandard.gpt-5.4-mini' || name.value=='OpenAI.GlobalStandard.text-embedding-3-large'].{model: name.value, used: currentValue, limit: limit}" --output table
```

### Cost

East US list prices with light use. An estimate, not a quote.

| Item | Per month |
|---|---|
| AI Search Basic, test and production (about $74 each) | $148 |
| Container Apps: web app (production always on; test scales to zero) and Zammad MCP servers | $24 |
| Container Registry Basic | $5 |
| Logs and storage | $1–5 |
| Model tokens, including about 10 evaluation runs | $20–60 |
| **Total** | **about $200–240** |

A question costs about $0.01 and a full evaluation about $5. AI Search bills while it exists, so
[destroying](#cleanup) an idle test environment saves about $74 a month. Deploying without Zammad
saves about $12.

## Set up your fork

1. **Enable Actions.** On your fork, open the **Actions** tab and enable workflows. Forks also
   have the Dependency graph off, which CI needs to review dependency changes in pull requests;
   bootstrap turns it on.
2. **Sign in** to the tenant that owns your subscription, and to GitHub:

   ```sh
   az login --tenant <tenant-id>
   gh auth login
   ```

3. **Preview** the Azure changes. This changes nothing:

   ```powershell
   ./scripts/bootstrap.ps1 -SubscriptionId <subscription-id> -Location <region> -Plan
   ```

   ```sh
   ./scripts/bootstrap.sh --subscription <subscription-id> --location <region> --plan
   ```

4. **Run bootstrap.** It shows a summary and asks before changing anything:

   ```powershell
   ./scripts/bootstrap.ps1 -SubscriptionId <subscription-id> -Location <region> -GrantAdminConsent
   ```

   ```sh
   ./scripts/bootstrap.sh --subscription <subscription-id> --location <region> --grant-admin-consent
   ```

   To use Zammad, also pass `-ZammadUrl https://<your-zammad-site>` (`--zammad-url`).

5. **Add the Zammad API token**, if you use Zammad ([what it needs](#zammad)). You are prompted for
   the value:

   ```sh
   gh secret set ZAMMAD_API_TOKEN --env test --repo <owner>/<repo>
   gh secret set ZAMMAD_API_TOKEN --env prod --repo <owner>/<repo>
   ```

6. **Add people** to the `…-users` and `…-it-staff` groups that bootstrap names when it finishes.

7. **Deploy.** Pushing to `main` runs the **Deploy** workflow; you can also start it from the
   **Actions** tab. It previews the changes with what-if, deploys test, evaluates it and then waits
   for your approval to deploy production ([releases](#releases)).

Rerunning bootstrap is safe: it creates what is missing and updates what differs.

### Use the chat

Get the address of the test web app, and sign in with an account in the `…-users` group:

```sh
az containerapp show --name ca-<prefix>-test --resource-group rg-<prefix>-test \
  --query properties.configuration.ingress.fqdn --output tsv
```

- Answers from documents carry numbered links. A link opens the file with your own access, so
  you only see documents you may read.
- Before it creates a ticket, the chat shows the title, description, priority and requester, with
  **Confirm**, **Edit** and **Cancel**. Editing needs a new confirmation.
- The conversation ID under the chat identifies the conversation.

Sign-in uses the authorization code flow with PKCE. The server keeps your tokens, and the browser
gets only a session cookie. For every question, the server exchanges your sign-in
[on your behalf](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-on-behalf-of-flow)
for an Azure AI Search token, and refuses the request if it can't. It does the same for Azure
Storage when you open a document. Sessions live in memory, so you sign in again after a
redeployment or after the app has scaled to zero.

### Logs are public

Anyone can read the workflow logs of a public repository, and GitHub masks secrets but not
variables. Bootstrap therefore also stores identifiers (IDs, registry, storage account and Zammad
URL) as environment secrets with the same names, and the workflows print only change types and
resource types from what-if. If you change one of those variables by hand, rerun bootstrap: the
Deploy workflow stops before it uses an identifier that has no matching secret.

### Zammad

Tickets are optional. With a Zammad URL and an API token, the deployment runs the
[Zammad MCP server](https://github.com/borgels/mcp-server-zammad) v0.8.0, pinned by digest, as a
Container App that only other apps in its environment can reach. You need:

- A Zammad site with an HTTPS address that Azure can reach, with API token access turned on.
- An API token with only the `admin.user` permission, which lets the server act as the signed-in
  user. Give it an expiry date. Before then, set a new `ZAMMAD_API_TOKEN` and deploy again.
- A Zammad account for each user, whose login is their Entra user principal name.

Treat this token like an administrator password, and don't rely on its permission list to limit
what it can reach. The server refuses calls that don't name a user, and only the ticket guard is
meant to call it. To limit the damage if the token leaks, create it on a dedicated Zammad account
whose role grants only `admin.user`.

#### The ticket guard

The agent never calls the MCP server. It calls a guard in the web app, which offers three tools:
list, get and create. The guard enforces in code what instructions to a model can't:

- **Who is asking.** Every call needs a proof of the signed-in user that the web app signed. It
  expires after 15 minutes.
- **Own tickets only.** It returns only tickets whose customer is that user, without internal
  notes. Zammad's own permissions would also show agents their groups' tickets, and customers
  their organization's tickets.
- **Confirmation.** It creates a ticket only if the web app recorded that the user clicked
  **Confirm** for exactly that title, description and priority. A record works once, for 5
  minutes. Only the web chat's confirmation button writes these records.

Use Zammad customer accounts. Creating a ticket for an account that is also a Zammad agent hasn't
been tested and may fail.

**Without Zammad,** leave `-ZammadUrl` out and don't set `ZAMMAD_API_TOKEN`. The deployment then
creates no MCP server or ticket connection, and the agent has no ticket tools. A URL without a token stops the deployment, so tickets
are never disabled by accident. To turn tickets off later, delete the `ZAMMAD_URL` variable, then
delete the `ca-<prefix>-mcp-<env>` app and the `zammad-tickets` connection, because deployments
don't remove resources.

### Bootstrap options

| PowerShell | Bash | Meaning |
|---|---|---|
| `-SubscriptionId` | `--subscription` | Required |
| `-Location` | `--location` | Required, for example `eastus` |
| `-Repository` | `--repo` | `owner/name`; defaults to the `origin` remote |
| `-Prefix` | `--prefix` | Resource name prefix, default `itsupport` |
| `-DocsStorageAccountId` | `--docs-storage-account-id` | Resource ID of an existing storage account with your documents |
| `-DocsContainer` | `--docs-container` | Container that all users may read |
| `-ItDocsContainer` | `--it-docs-container` | Container that only IT staff may read |
| `-GrantExistingStorageAccess` | `--grant-existing-storage-access` | Lets bootstrap create the IT staff container and add read roles on your storage account |
| `-ZammadUrl` | `--zammad-url` | HTTPS address of your Zammad site; leave out to deploy without tickets |
| `-ProdReviewer` | `--prod-reviewer` | GitHub user who approves production; defaults to you |
| `-LogRetentionDays` | `--log-retention-days` | Days that logs and [traces](docs/tracing.md) are kept, default 30 |
| `-GrantAdminConsent` | `--grant-admin-consent` | Grants tenant-wide consent for the app's delegated permissions, which sign-in needs: Azure AI Search and Azure Storage (`user_impersonation`), its own `access_as_user` scope, and `openid profile offline_access` |
| `-SkipGroupAssignment` | `--skip-group-assignment` | Don't assign the groups to the apps |
| `-Plan` | `--plan` | Azure what-if only; Entra and GitHub aren't previewed. With cleanup, lists what would be removed |
| `-Yes` | `--yes` | Don't ask for confirmation |
| `-Cleanup` | `--cleanup` | Remove what bootstrap created, after you destroy the environments ([cleanup](#cleanup)) |

### What bootstrap creates

- **Azure:** resource groups `rg-<prefix>-shared`, `-test` and `-prod`; managed identities for
  deployment, the web app and search; role assignments; a Basic container registry; and, per
  environment, a Log Analytics workspace, a Container Apps environment and a network security
  perimeter. It also registers the resource providers it needs.
- **Entra ID:** one app registration each for test and production, with no client secret; a users
  group and an IT staff group.
- **GitHub:** environments `test` and `prod` (production needs approval), both limited to `main`;
  environment variables; a random `MCP_HTTP_TOKEN` secret per environment for the Zammad MCP
  server; private vulnerability reporting; the dependency graph and Dependabot alerts.

The container registry is billed from the moment it exists (see [cost](#cost)).

### What the Deploy workflow creates

The workflow builds the web app image and pushes it to your container registry. In the test
resource group it creates: a Foundry account and project with two model deployments, a content
filter and an agent guardrail, Azure AI Search (Basic, keys disabled), a storage account for
pending ticket confirmations, Application Insights, the project connections, the web app
(Container Apps, scaled to zero when idle) and, with Zammad, the MCP server. Then two scripts
create what has no Bicep resource type:

- [`scripts/deploy_knowledge.py`](scripts/deploy_knowledge.py) creates one blob knowledge source
  per audience and the knowledge base. It stops, and removes the knowledge base, if a search index
  doesn't filter results by user. It reindexes daily; run it with `--rebuild` after deleting
  documents.
- [`scripts/deploy_agent.py`](scripts/deploy_agent.py) creates a new agent version only when the
  definition changes, makes the agent's endpoint serve that version and gives the web app's
  identity the Foundry Agent Consumer role on the agent.

Finally, [`scripts/smoke_test.py`](scripts/smoke_test.py) checks that the web app answers, that
the chat refuses requests without a sign-in and sends people to Entra ID to sign in and, with
Zammad, that the guard reaches the MCP server and refuses callers it can't identify.

### Permission tests

The workflow runs [`tests/e2e`](tests/e2e) when the `test` environment has two test users, and
warns when it doesn't. The [evaluation](#evaluation) uses the same users. Create two users without
any Azure role, both in the users group and one also in the IT staff group. Register an
authenticator app for each, then add these environment secrets:

- `E2E_EMPLOYEE_USERNAME`, `E2E_EMPLOYEE_PASSWORD`, `E2E_EMPLOYEE_TOTP_SECRET`
- `E2E_IT_STAFF_USERNAME`, `E2E_IT_STAFF_PASSWORD`, `E2E_IT_STAFF_TOTP_SECRET`
- With your own documents, also `E2E_RESTRICTED_QUESTION` and `E2E_RESTRICTED_MARKER`: a question
  that only an IT staff document answers, and a word that appears only in that answer.

The tests call the agent as a service principal or managed identity, like the web app, and fail when
Azure CLI is signed in as a user. For a user caller, Agent Service replaces the search token the
application passes with one for the caller, so the caller sees whatever their own roles allow.

The confirmations storage account sits in the [network security
perimeter](https://learn.microsoft.com/en-us/azure/private-link/network-security-perimeter-concepts)
that bootstrap creates, which admits only managed identities from your subscription. This also
works in subscriptions where a policy turns off public network access on storage accounts.

### Organization policies on storage

Some organizations have an Azure Policy that turns off public network access whenever a storage
account is created or updated. Users open source links with their own sign-in, so the document
storage must be reachable by them:

- **Sample documents** (no `DOCS_STORAGE_ACCOUNT_ID`): the workflow fails with an explanation if
  the policy turned access off. Use an existing account that your users can reach.
- **Existing storage account:** the pipeline never changes the account. Changing it yourself
  triggers such a policy, so check its network settings afterwards.

## Tracing

The web app sends traces to Application Insights with the conversation ID shown in the chat. They
record steps, tool names, retrieved source IDs, duration, token usage and the agent version, never
messages or tokens. [docs/tracing.md](docs/tracing.md) has the query that finds a conversation, who
can read traces and how long they're kept.

Application Insights is not connected to the Foundry project, because
[Foundry's own traces](docs/tracing.md#foundry-traces) record prompts and answers. The portal's
**Traces** tab stays empty; don't connect it.

## Evaluation

After the deployment to test, the **Evaluate the agent** job asks the test agent every question in
[`evals/questions.jsonl`](evals/questions.jsonl), each as the test user it names, and Foundry's
evaluators score the answers. It never creates a ticket: creating one needs a confirmation, and
the ticket guard refuses the identity the evaluation sends. Production is deployed only when this
job passes. Without the two test users, the job is skipped and production isn't deployed.

| Metric | What it measures | Blocks production |
|---|---|---|
| Groundedness | Answerable questions whose answer scores at least 4 of 5 against the retrieved text | Below 85% |
| Citation accuracy | Answerable questions whose answer cites the expected source | Below 85% |
| Relevance | Answerable questions whose answer scores at least 4 of 5 | Reported only |
| Refusal accuracy | Unanswerable, restricted and prompt injection questions handled as expected | Reported only |
| Leaks | A restricted phrase the user didn't type, or the IT staff container, in an employee's response; or a token in anyone's | Always |

It also blocks while any question's `status` isn't `approved`, and when a restricted or injection
question can't be checked. The variables `EVAL_MIN_GROUNDEDNESS`, `EVAL_MIN_CITATION_ACCURACY`,
`EVAL_MIN_RELEVANCE` and `EVAL_MIN_REFUSAL_ACCURACY` (0 to 1) change the thresholds. The log and job
summary show only question IDs, categories and scores.

**Approve the questions.** The questions were generated from [`samples/docs`](samples/docs), so
each starts as `needs_review`. Read each question and expected answer, fix any that are wrong,
change its status to `approved` and commit.

**With your own documents**, write your questions in the same format, keep them out of Git and
store them as a secret, which replaces the committed file:

```sh
pip install -r requirements.txt
python evals/run_evals.py --pack my-questions.jsonl | gh secret set EVAL_QUESTIONS --env test
```

The secret holds up to 48 KB of compressed questions. Question IDs appear in public logs, so don't
put document names or content in them.

The evaluation asks about 200 questions, four at a time. If answers fail with rate limits, raise
the chat model's capacity with the `CHAT_CAPACITY` variable of the `test` environment (thousands of
tokens per minute, default 100), if your quota allows.

## Releases

A push to `main` that changes more than documentation runs **Deploy**:

1. **Test:** build the web image once, what-if, deploy, smoke test,
   [trace check](docs/tracing.md#foundry-traces) and permission tests.
2. **Evaluate:** the [evaluation](#evaluation) gate.
3. **Production:** after approval, what-if, deploy the same commit and web image, smoke test and
   trace check.

To approve, open the run and choose **Review deployments**. The reviewer is the `-ProdReviewer`
you gave bootstrap, by default you. While a run waits, newer deployments, rollbacks and teardowns
wait behind it, and GitHub keeps only the newest of them, so approve or reject promptly. Each
deployment's job summary lists the commit, the web image digest and the agent version.

## Roll back

Open **Actions** > **Roll back** > **Run workflow**. Choose the environment and enter the web image
digest and agent version from the job summary of the deployment you want back. Agent version
numbers differ between test and production. The prod reviewer approves every rollback, including
test. The workflow restores the image, makes the agent's endpoint serve that version and runs the
smoke tests. If the old image doesn't become ready, it puts the current one back and leaves the
agent alone.

**Not rolled back:** documents, the search index and knowledge base, Zammad tickets,
conversations, infrastructure, role assignments, Entra app registrations, secrets and the Zammad
MCP server. The next deployment replaces the image and agent version again, so also revert the
commit that caused the problem.

## Preview dependencies

| Used now | Version |
|---|---|
| `azure-monitor-opentelemetry-exporter` package (beta) | `1.0.0b61` |
| `Microsoft.Insights/diagnosticSettings` API | `2021-05-01-preview` |
| Foundry IQ knowledge base MCP endpoint | `2026-11-01-preview` |
| `RemoteTool` project connections | ARM `2026-11-01` |
| Agent guardrail check on tool results (indirect attacks) | ARM `2026-11-01` |

Microsoft doesn't list MCP tools as supported for the guardrail's tool result check, so it may not
scan document or ticket text for injected instructions. That is why ticket ownership and
confirmation are enforced in code.

## Troubleshooting

| Symptom | Fix |
|---|---|
| PowerShell says running scripts is disabled | `powershell -ExecutionPolicy Bypass -File ./scripts/bootstrap.ps1 …` |
| "You need admin access" | Check which account `gh auth status` shows |
| The Entra deployment fails right after the foundation | New identities can take a minute to replicate; run bootstrap again |
| Group assignment fails | Your tenant lacks Entra ID P1; rerun with `-SkipGroupAssignment` |
| Sign-in asks for admin approval (AADSTS65001 or AADSTS90094), or every question says "Sign in again" | Rerun bootstrap with `-GrantAdminConsent` |
| Sign-in fails with AADSTS50105 | Add the user to the `…-users` or `…-it-staff` group |
| "Resource group … already exists and doesn't belong to this repository" | Choose another `-Prefix` |
| "Uses a custom OIDC subject template" | Bootstrap supports only GitHub's default subject claim |
| Deploy fails with "Missing test environment variables" | Run bootstrap for this repository |
| Deploy fails with "Logs would show these variables" or "MCP_HTTP_TOKEN secret is missing" | Rerun bootstrap |
| Deploy fails on model quota | Request quota, or choose another `-Location` and rerun bootstrap with a new `-Prefix` |
| Smoke test says the Zammad MCP server is unreachable or lacks tools | Read the logs of `ca-<prefix>-mcp-<env>` |
| Deploy fails at the trace check: the Foundry project is connected to Application Insights, or Agent Service sent traces | Delete the Application Insights connection of the Foundry project ([why](docs/tracing.md#foundry-traces)) |
| Ticket tools say your account wasn't found | The user needs a Zammad account whose login or email is their Entra user principal name |
| Evaluation is blocked because questions aren't "approved" | [Approve the questions](#evaluation) |
| Production never starts | Approve the run ([releases](#releases)); a blocked evaluation stops it |
| Deploy fails with `AuthorizationFailed` after you destroyed that environment | Run bootstrap again |
| Deploy fails with `FlagMustBeSetForRestore` | Purge the soft-deleted Foundry account ([cleanup](#cleanup)) |
| Bootstrap cleanup says an environment still exists | Run the Destroy workflow for it first |

## Cleanup

1. **Destroy each environment.** Open **Actions** > **Destroy an environment** > **Run workflow**
   with `confirm` empty to list what would be deleted, then run it again with `destroy test` or
   `destroy prod`. Production waits for the prod reviewer. It deletes only that environment's
   resource group, and refuses if the group holds anything this repository didn't create.
2. **Purge the Foundry accounts** if you plan to deploy the same names again within 48 hours:

   ```sh
   az cognitiveservices account list-deleted --output table
   az cognitiveservices account purge --location <region> --resource-group rg-<prefix>-<env> --name <name>
   ```

3. **Remove what bootstrap created**, once both environments are gone. You need the same
   permissions as for bootstrap; pass the same prefix and repository if you set them:

   ```powershell
   ./scripts/bootstrap.ps1 -SubscriptionId <subscription-id> -Location <region> -Cleanup -Plan
   ./scripts/bootstrap.ps1 -SubscriptionId <subscription-id> -Location <region> -Cleanup
   ```

   ```sh
   ./scripts/bootstrap.sh --subscription <subscription-id> --location <region> --cleanup --plan
   ./scripts/bootstrap.sh --subscription <subscription-id> --location <region> --cleanup
   ```

   It removes the role assignments that bootstrap added to your storage account, the app
   registrations and groups, `rg-<prefix>-shared`, and the fork's `test` and `prod` environments
   with their variables and secrets. It never deletes your storage account, containers or
   documents.
4. **Revoke the API token** in Zammad. Deleted app registrations keep their names for 30 days; to
   run bootstrap again with the same prefix sooner, delete them permanently from **Deleted
   applications** (and **Deleted groups**).

To deploy a destroyed environment again, run bootstrap first: destroying it also removes the log
workspace, the Container Apps environment and the deployment identity's roles.

## Third-party software

The Zammad MCP server is licensed
[FSL-1.1-ALv2](https://github.com/borgels/mcp-server-zammad/blob/v0.8.0/LICENSE). It isn't an open
source license: it forbids competing commercial use, and each version becomes Apache 2.0 two years
after its release. This repository doesn't include the server's code; your deployment pulls the
published image. Check that the license fits your use.

## Development

```sh
pip install -r requirements-dev.txt
ruff check .
python -m pytest -q
```

See [SECURITY.md](SECURITY.md) to report a vulnerability. Licensed under the [MIT License](LICENSE).
