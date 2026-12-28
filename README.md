# IT-Support-Agent
This repository contains the code for the IT support agent, the running example in my book on Forward Deployed Engineering (Packt). The agent helps employees resolve common IT issues in a portal chat. It answers questions with a link to the source and creates a ticket only after the user confirms the details.

> **Status: under construction.** The repository has the bootstrap scripts and CI. The application,
> the agent and the deployment workflows aren't here yet, so there is nothing to chat with. The
> design is in [docs/PLAN.md](docs/PLAN.md).

## Target architecture

```mermaid
flowchart LR
  U[Browser] -->|Entra sign-in| W[Container App<br/>web chat + backend]
  W -->|user token| A[Foundry Agent Service<br/>one agent]
  A --> K[Foundry IQ knowledge base<br/>knowledge_base_retrieve only]
  K --> S[(Azure AI Search)]
  S -.-> B[(Blob containers<br/>one per audience)]
  A --> G[Ticket guard]
  G --> Z[Zammad MCP server]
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

5. **Add the Zammad token**, if you use Zammad. You are prompted for the value:

   ```sh
   gh secret set ZAMMAD_MCP_TOKEN --env test --repo <owner>/<repo>
   gh secret set ZAMMAD_MCP_TOKEN --env prod --repo <owner>/<repo>
   ```

6. **Add people** to the `…-users` and `…-it-staff` groups that bootstrap names when it finishes.

Rerunning bootstrap is safe: it creates what is missing and updates what differs.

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
| `-ZammadMcpUrl` | `--zammad-mcp-url` | HTTPS URL of your Zammad MCP server; leave out to deploy without tickets |
| `-ProdReviewer` | `--prod-reviewer` | GitHub user who approves production; defaults to you |
| `-GrantAdminConsent` | `--grant-admin-consent` | Grants tenant-wide consent for the app's delegated permissions |
| `-SkipGroupAssignment` | `--skip-group-assignment` | Don't assign the groups to the apps |
| `-Plan` | `--plan` | Azure what-if only; Entra and GitHub aren't previewed |
| `-Yes` | `--yes` | Don't ask for confirmation |

### What bootstrap creates

- **Azure:** resource groups `rg-<prefix>-shared`, `-test` and `-prod`; managed identities for
  deployment, the web app and search; role assignments; a Basic container registry; and, per
  environment, a Log Analytics workspace and a Container Apps environment. It also registers the
  resource providers it needs.
- **Entra ID:** one app registration each for test and production, with no client secret; a users
  group and an IT staff group.
- **GitHub:** environments `test` and `prod` (production needs approval), both limited to `main`;
  environment variables; private vulnerability reporting; the dependency graph and Dependabot
  alerts.

The container registry is billed from the moment it exists (about $5 a month). The full solution is
estimated at $190–230 a month, mostly Azure AI Search; see [docs/PLAN.md](docs/PLAN.md#10-estimated-monthly-cost).

## Preview dependencies

| Used now | Version |
|---|---|
| `Microsoft.Insights/diagnosticSettings` API | `2021-05-01-preview` |

The finished solution will also depend on preview features of Foundry and Azure AI Search; they are
listed in [docs/PLAN.md](docs/PLAN.md#6-infrastructure).

## Troubleshooting

| Symptom | Fix |
|---|---|
| PowerShell says running scripts is disabled | `powershell -ExecutionPolicy Bypass -File ./scripts/bootstrap.ps1 …` |
| "You need admin access" | Check which account `gh auth status` shows |
| The Entra deployment fails right after the foundation | New identities can take a minute to replicate; run bootstrap again |
| Group assignment fails | Your tenant lacks Entra ID P1; rerun with `-SkipGroupAssignment` |
| "Resource group … already exists and doesn't belong to this repository" | Choose another `-Prefix` |
| "Uses a custom OIDC subject template" | Bootstrap supports only GitHub's default subject claim |

## Cleanup

Until the destroy workflow exists, remove by hand what bootstrap created:

1. Delete the three `rg-<prefix>-*` resource groups.
2. Delete the two app registrations and two groups in Entra ID. To run bootstrap again with the same
   prefix, also permanently delete them from **Deleted applications** and **Deleted groups**.
3. If you used `-GrantExistingStorageAccess`, remove those role assignments from your storage
   account. Don't delete the account.
4. Delete the `test` and `prod` environments on your fork.

## Development

```sh
pip install -r requirements-dev.txt
ruff check .
python -m pytest -q
```

See [SECURITY.md](SECURITY.md) to report a vulnerability. Licensed under the [MIT License](LICENSE).
