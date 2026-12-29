#!/usr/bin/env bash
# Prepares your Azure subscription, Entra ID tenant and GitHub repository for deployment.
# Run once before the first deployment, from a clone of your fork. Safe to rerun.
set -euo pipefail
export MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL='*'

usage() {
  cat <<'EOF'
Usage: ./scripts/bootstrap.sh --subscription ID --location REGION [options]

  --repo OWNER/NAME               Repository to configure (default: the origin remote)
  --prefix NAME                   Name prefix for resources (default: itsupport)
  --docs-storage-account-id ID    Existing storage account; omit to let the deployment create one
  --docs-container NAME           Documents for all staff (default: policies-and-operational-procedures)
  --it-docs-container NAME        Documents for IT staff (default: it-staff-documents)
  --zammad-url URL                Zammad site address (https); omit to deploy without ticket tools
  --prod-reviewer LOGIN           GitHub user who approves production (default: you)
  --log-retention-days DAYS       Days that logs and traces are kept, 30-730 (default: 30)
  --grant-admin-consent           Grant tenant-wide consent to the web app permissions
  --grant-existing-storage-access Create the IT staff container and add role assignments on your storage account
  --skip-group-assignment         Don't assign groups to the apps (needed without Entra ID P1)
  --cleanup                       Remove what this script created outside the environment resource
                                  groups. Run the Destroy workflow for test and prod first.
  --plan                          Show what would be created or removed, and change nothing
  --yes                           Don't ask for confirmation

It never reads your Zammad API token. See README.md for the permissions needed.
EOF
}

providers=(
  Microsoft.App Microsoft.CognitiveServices Microsoft.ContainerRegistry Microsoft.Insights
  Microsoft.ManagedIdentity Microsoft.Network Microsoft.OperationalInsights Microsoft.Search Microsoft.Storage
)
# Resource apps whose delegated permissions the web app requests.
resource_apps=(880da380-985e-4198-81b9-e05b1cc53158 e406a681-f3d4-42a8-90b6-c2b029497af1)
# Variables that identify your tenant or resources. Each also becomes a secret, so workflow logs mask it.
masked_names=(
  AZURE_CLIENT_ID AZURE_TENANT_ID AZURE_SUBSCRIPTION_ID CONTAINER_REGISTRY_NAME ENTRA_CLIENT_ID
  USERS_GROUP_ID IT_STAFF_GROUP_ID DOCS_STORAGE_ACCOUNT_ID ZAMMAD_URL
)
stages=(test prod)

die() {
  printf 'Error: %s\n' "$*" >&2
  exit 1
}

# The Azure CLI on Windows ends lines with CRLF.
azq() { az "$@" | tr -d '\r'; }
ghq() { gh "$@" | tr -d '\r'; }

matches() {
  local LC_ALL=C
  [[ $1 =~ $2 ]]
}

lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

# Prints the resource groups with this prefix that exist. Stops if another repository owns one.
own_groups() {
  local group exists owner
  for group in "rg-$prefix-shared" "rg-$prefix-test" "rg-$prefix-prod"; do
    exists=$(azq group exists --subscription "$subscription" --name "$group")
    if [[ $exists == true ]]; then
      owner=$(azq group show --subscription "$subscription" --name "$group" --query tags.repository --output tsv)
      [[ $(lower "$owner") == "$(lower "$repo")" ]] ||
        die "Resource group $group already exists and doesn't belong to this repository. Choose another --prefix."
      printf '%s\n' "$group"
    fi
  done
}

has_deployment() {
  az deployment sub show --subscription "$subscription" --name "$1" >/dev/null 2>&1
}

# Removes what this script created. The environment resource groups are deleted by the Destroy workflow.
remove_bootstrap() {
  local foundation="it-support-$prefix-foundation-$location" entra="it-support-$prefix-entra-$location"
  local owner existing storage apps='' groups='' principals=' ' stage name value id principal
  local docs_sub='' lines assignments='' found_apps='' found_groups='' environments='' shared=''

  has_deployment "$foundation" || die "No bootstrap with prefix $prefix in $location was found. Check --prefix and --location."
  owner=$(azq deployment sub show --subscription "$subscription" --name "$foundation" --query properties.parameters.githubRepository.value --output tsv)
  [[ $(lower "$owner") == "$(lower "$repo")" ]] || die "The bootstrap with prefix $prefix belongs to another repository. Nothing was changed."
  existing=$(own_groups)
  if [[ $'\n'$existing$'\n' == *$'\n'rg-$prefix-test$'\n'* || $'\n'$existing$'\n' == *$'\n'rg-$prefix-prod$'\n'* ]]; then
    die 'Run the Destroy workflow for test and prod first. Nothing was changed.'
  fi

  storage=$storage_id
  if [[ -z $storage ]]; then
    storage=$(gh variable get DOCS_STORAGE_ACCOUNT_ID --env test --repo "$repo" 2>/dev/null | tr -d '\r') || storage=''
  fi
  if has_deployment "$entra"; then
    for name in testClientId prodClientId; do
      value=$(deployment_output "$entra" "$name")
      apps+="${value:+$value }"
    done
    for name in usersGroupId itStaffGroupId; do
      value=$(deployment_output "$entra" "$name")
      groups+="${value:+$value }"
    done
  fi
  if (($(wc -w <<<"$apps") < 2 || $(wc -w <<<"$groups") < 2)); then
    echo "Warning: some Entra object IDs couldn't be read. Look for app registrations and groups named with '$prefix-' and delete them by hand." >&2
  fi
  for stage in "${stages[@]}"; do
    value=$(deployment_output "$foundation" "${stage}SearchPrincipalId")
    principals+="$value "
    value=$(deployment_output "$foundation" "${stage}DeployPrincipalId")
    principals+="$value "
  done
  principals+="$groups"

  if [[ -n $storage ]]; then
    IFS=/ read -r _ _ docs_sub _ <<<"$storage"
    lines=$(azq role assignment list --all --subscription "$docs_sub" --query '[].[principalId, id]' --output tsv)
    while IFS=$'\t' read -r principal id; do
      if [[ -n $id && $principals == *" $principal "* && $(lower "$id") == "$(lower "$storage")/"* ]]; then
        assignments+="$id "
      fi
    done <<<"$lines"
  fi
  for id in $apps; do
    if az ad app show --id "$id" >/dev/null 2>&1; then found_apps+="$id "; fi
  done
  for id in $groups; do
    if az ad group show --group "$id" >/dev/null 2>&1; then found_groups+="$id "; fi
  done
  for stage in "${stages[@]}"; do
    if gh api "repos/$repo/environments/$stage" >/dev/null 2>&1; then environments+="$stage "; fi
  done
  if [[ $'\n'$existing$'\n' == *$'\n'rg-$prefix-shared$'\n'* ]]; then shared="rg-$prefix-shared"; fi

  cat <<EOF

Removes what bootstrap created for $repo with prefix $prefix:
  Storage: $(wc -w <<<"$assignments" | tr -d ' ') role assignments on your storage account (the account and its documents stay)
  Entra:   $(wc -w <<<"$found_apps" | tr -d ' ') app registrations and $(wc -w <<<"$found_groups" | tr -d ' ') groups
  Azure:   $(wc -w <<<"$shared" | tr -d ' ') shared resource group, with the identities and container images
  GitHub:  $(wc -w <<<"$environments" | tr -d ' ') environments, with their variables and secrets

EOF
  if [[ $plan == true ]]; then
    echo 'Plan only: nothing was changed.'
    return
  fi
  if [[ $yes != true ]]; then
    read -r -p "Type $prefix to delete these: " value || value=''
    if [[ $value != "$prefix" ]]; then
      echo 'Cancelled.'
      return
    fi
  fi

  for id in $assignments; do az role assignment delete --subscription "$docs_sub" --ids "$id"; done
  for id in $found_apps; do az ad app delete --id "$id"; done
  for id in $found_groups; do az ad group delete --group "$id"; done
  if [[ -n $shared ]]; then az group delete --subscription "$subscription" --name "$shared" --yes; fi
  for stage in $environments; do gh api --method DELETE "repos/$repo/environments/$stage" >/dev/null; done

  cat <<'EOF'
Done. Also:
  - If you used Zammad, revoke the API token you created for this agent.
  - Deleted app registrations keep their names for 30 days. To bootstrap again with the same prefix
    sooner, delete them permanently (Entra ID > App registrations > Deleted applications).
EOF
}

subscription=''
location=''
repo=''
prefix='itsupport'
storage_id=''
docs_container='policies-and-operational-procedures'
it_container='it-staff-documents'
zammad_url=''
reviewer=''
retention=30
consent=false
grant_storage=false
skip_groups=false
remove=false
plan=false
yes=false

while (($#)); do
  case "$1" in
    --grant-admin-consent) consent=true ;;
    --grant-existing-storage-access) grant_storage=true ;;
    --skip-group-assignment) skip_groups=true ;;
    --cleanup) remove=true ;;
    --plan) plan=true ;;
    --yes) yes=true ;;
    -h | --help)
      usage
      exit 0
      ;;
    --*)
      (($# > 1)) || die "$1 needs a value."
      case "$1" in
        --subscription) subscription=$2 ;;
        --location) location=$2 ;;
        --repo) repo=$2 ;;
        --prefix) prefix=$2 ;;
        --docs-storage-account-id) storage_id=$2 ;;
        --docs-container) docs_container=$2 ;;
        --it-docs-container) it_container=$2 ;;
        --zammad-url) zammad_url=$2 ;;
        --prod-reviewer) reviewer=$2 ;;
        --log-retention-days) retention=$2 ;;
        *) die "Unknown option $1." ;;
      esac
      shift
      ;;
    *) die "Unknown option $1." ;;
  esac
  shift
done

[[ -n $subscription ]] || die '--subscription is required.'
[[ -n $location ]] || die '--location is required.'
location=$(lower "$location")
guid='^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$'
matches "$subscription" "$guid" || die 'Invalid value for --subscription.'
matches "$location" '^[a-z0-9]+$' || die 'Invalid value for --location.'
matches "$prefix" '^[a-z][a-z0-9-]{1,14}[a-z0-9]$' || die 'Invalid value for --prefix: 3-16 lowercase letters, digits or hyphens.'
for container in "$docs_container" "$it_container"; do
  if ! matches "$container" '^[a-z0-9](-?[a-z0-9])+$' || ((${#container} < 3 || ${#container} > 63)); then
    die "Invalid container name: $container."
  fi
done
[[ $docs_container != "$it_container" ]] || die '--docs-container and --it-docs-container must differ.'
if [[ -n $zammad_url ]]; then
  matches "$zammad_url" '^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~/-]*)?$' || die 'Invalid value for --zammad-url.'
fi
if [[ -n $reviewer ]]; then
  matches "$reviewer" '^[A-Za-z0-9-]{1,39}$' || die 'Invalid value for --prod-reviewer.'
fi
reviewer_requested=${reviewer:+true}
if ! matches "$retention" '^[1-9][0-9]{1,2}$' || ((retention < 30 || retention > 730)); then
  die 'Invalid value for --log-retention-days: 30-730.'
fi
if [[ -n $storage_id ]]; then
  shopt -s nocasematch
  matches "$storage_id" '^/subscriptions/[0-9a-f-]{36}/resourceGroups/[a-z0-9._()-]+/providers/Microsoft\.Storage/storageAccounts/[a-z0-9]{3,24}$' ||
    die 'Invalid value for --docs-storage-account-id.'
  shopt -u nocasematch
fi
[[ $grant_storage != true || -n $storage_id ]] || die '--grant-existing-storage-access needs --docs-storage-account-id.'

for tool in az gh git; do
  command -v "$tool" >/dev/null || die "$tool is not installed or not on PATH."
done

cd "$(dirname "${BASH_SOURCE[0]}")/.."
tmp=.bootstrap/$$
previous_subscription=''
cleanup() {
  if [[ -n $previous_subscription ]]; then
    az account set --subscription "$previous_subscription" || true
  fi
  rm -rf "$tmp"
}
trap cleanup EXIT
mkdir -p "$tmp"

# Usage: write_parameters NAME key=json ...   Prints the @file argument for az.
write_parameters() {
  local path="$tmp/$1.json" separator='' pair
  shift
  {
    # $schema is a literal JSON key.
    # shellcheck disable=SC2016
    printf '{"$schema":"https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#","contentVersion":"1.0.0.0","parameters":{'
    for pair in "$@"; do
      printf '%s"%s":{"value":%s}' "$separator" "${pair%%=*}" "${pair#*=}"
      separator=,
    done
    printf '}}\n'
  } >"$path"
  printf '@%s' "$path"
}

deployment_output() {
  azq deployment sub show --subscription "$subscription" --name "$1" --query "properties.outputs.$2.value" --output tsv
}

tenant=$(azq account show --subscription "$subscription" --query tenantId --output tsv)
subscription_name=$(azq account show --subscription "$subscription" --query name --output tsv)

if [[ -z $repo ]]; then
  origin=$(git remote get-url origin)
  origin=${origin%/}
  origin=${origin%.git}
  [[ $origin =~ github\.com[:/]([^/]+/[^/]+)$ ]] || die 'Could not read the repository from the origin remote. Pass --repo OWNER/NAME.'
  repo=${BASH_REMATCH[1]}
fi
matches "$repo" '^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$' || die 'Invalid value for --repo.'
repo=$(ghq repo view "$repo" --json nameWithOwner --jq .nameWithOwner)
permission=$(ghq repo view "$repo" --json viewerPermission --jq .viewerPermission)
[[ $permission == ADMIN ]] || die "You need admin access to $repo. Check 'gh auth status'."
if [[ $remove == true ]]; then
  # Entra commands act in the current subscription's tenant.
  previous_subscription=$(azq account show --query id --output tsv)
  az account set --subscription "$subscription"
  remove_bootstrap
  exit 0
fi
use_default=$(ghq api "repos/$repo/actions/oidc/customization/sub" --jq .use_default)
[[ $use_default == true ]] || die "$repo uses a custom OIDC subject template, which this script doesn't support."
subject_prefix=$(ghq api "repos/$repo/actions/oidc/customization/sub" --jq .sub_claim_prefix)
subject_prefix=${subject_prefix:-repo:$repo}
matches "$subject_prefix" '^repo:[A-Za-z0-9._@/-]+$' || die 'Unexpected OIDC subject prefix.'
actions_enabled=$(ghq api "repos/$repo/actions/permissions" --jq .enabled)
if [[ $actions_enabled != true ]]; then
  echo "Warning: GitHub Actions is disabled. Enable it on the repository's Actions tab before deploying." >&2
fi
[[ -n $reviewer ]] || reviewer=$(ghq api user --jq .login)
reviewer_id=$(ghq api "users/$reviewer" --jq .id)
matches "$reviewer_id" '^[0-9]+$' || die "Could not look up the GitHub user $reviewer."

own_groups >/dev/null

storage_note='none (the deployment creates one with fictional sample documents)'
if [[ -n $storage_id ]]; then
  IFS=/ read -r _ _ docs_subscription _ docs_group _ _ _ docs_account <<<"$storage_id"
  docs_tenant=$(azq account show --subscription "$docs_subscription" --query tenantId --output tsv)
  [[ $docs_tenant == "$tenant" ]] || die 'The storage account must be in the same Entra tenant as the subscription.'
  hns=$(azq storage account show --subscription "$docs_subscription" --resource-group "$docs_group" --name "$docs_account" --query isHnsEnabled --output tsv)
  if [[ $hns == true ]]; then
    kind='ADLS Gen2 (hierarchical namespace on)'
  else
    kind='Standard Blob: permissions are per container only, so use one container per audience'
  fi
  change='no change'
  if [[ $grant_storage == true ]]; then
    change="create container $it_container if missing and add read role assignments"
  fi
  storage_note="$docs_account ($kind); $change"
fi

consent_note='no (an administrator must grant it before anyone can sign in)'
[[ $consent == true ]] && consent_note='yes'
cat <<EOF

Subscription:     $subscription_name ($subscription)
Tenant:           $tenant
Region:           $location
Repository:       $repo
Existing storage: $storage_note
Admin consent:    $consent_note

Creates or updates:
  Azure:  rg-$prefix-shared, rg-$prefix-test, rg-$prefix-prod, identities, role assignments, a
          container registry, Log Analytics, Container Apps environments and network security perimeters
  Entra:  app registrations for test and prod (no client secret), a users group and an IT staff group
  GitHub: environments test and prod (prod approver: $reviewer, unless one is already set),
          environment variables, a random token for the Zammad MCP server, private vulnerability
          reporting, dependency graph and Dependabot alerts

EOF

foundation_parameters=$(write_parameters foundation \
  "location=\"$location\"" \
  "prefix=\"$prefix\"" \
  "githubRepository=\"$repo\"" \
  "githubSubjectPrefix=\"$subject_prefix\"" \
  "logRetentionDays=$retention")

if [[ $plan == true ]]; then
  az deployment sub what-if --subscription "$subscription" --location "$location" --template-file infra/foundation.bicep --parameters "$foundation_parameters"
  echo 'Plan only: nothing was changed. Entra and GitHub changes are not covered by what-if.'
  exit 0
fi
if [[ $yes != true ]]; then
  read -r -p 'Proceed? (y/N) ' answer || answer=''
  if [[ $answer != [yY]* ]]; then
    echo 'Cancelled.'
    exit 0
  fi
fi

previous_subscription=$(azq account show --query id --output tsv)
az account set --subscription "$subscription"

for namespace in "${providers[@]}"; do
  state=$(azq provider show --namespace "$namespace" --query registrationState --output tsv)
  if [[ $state != Registered ]]; then
    echo "Registering $namespace..."
    az provider register --namespace "$namespace" --wait
  fi
done

echo 'Deploying the Azure foundation...'
foundation="it-support-$prefix-foundation-$location"
az deployment sub create --subscription "$subscription" --name "$foundation" --location "$location" \
  --template-file infra/foundation.bicep --parameters "$foundation_parameters" --output none
suffix=$(deployment_output "$foundation" suffix)
registry=$(deployment_output "$foundation" registryName)

for app_id in "${resource_apps[@]}"; do
  if ! az ad sp show --id "$app_id" >/dev/null 2>&1; then
    az ad sp create --id "$app_id" --output none
  fi
done

echo 'Creating the Entra app registrations and groups...'
environments=''
for stage in "${stages[@]}"; do
  domain=$(deployment_output "$foundation" "${stage}DefaultDomain")
  web_principal=$(deployment_output "$foundation" "${stage}WebPrincipalId")
  environments+="${environments:+,}{\"name\":\"$stage\",\"redirectUri\":\"https://ca-$prefix-$stage.$domain/auth/callback\",\"webPrincipalId\":\"$web_principal\"}"
done
assign_groups=true
[[ $skip_groups == true ]] && assign_groups=false
entra_parameters=$(write_parameters entra \
  "prefix=\"$prefix\"" \
  "suffix=\"$suffix\"" \
  "environments=[$environments]" \
  "grantAdminConsent=$consent" \
  "assignGroupsToApps=$assign_groups")
entra="it-support-$prefix-entra-$location"
if ! az deployment sub create --subscription "$subscription" --name "$entra" --location "$location" \
  --template-file infra/entra.bicep --parameters "$entra_parameters" --output none; then
  die 'The Entra deployment failed. New objects can take a minute to replicate, so try again. Assigning groups to apps needs Entra ID P1: without it, rerun with --skip-group-assignment.'
fi
users_group=$(deployment_output "$entra" usersGroupId)
it_staff_group=$(deployment_output "$entra" itStaffGroupId)

if [[ $grant_storage == true ]]; then
  echo 'Granting read access on the existing storage account...'
  storage_args=(--subscription "$docs_subscription" --resource-group "$docs_group" --storage-account "$docs_account")
  exists=$(azq storage container-rm exists "${storage_args[@]}" --name "$docs_container" --query exists --output tsv)
  [[ $exists == true ]] || die "Container $docs_container doesn't exist in $docs_account."
  exists=$(azq storage container-rm exists "${storage_args[@]}" --name "$it_container" --query exists --output tsv)
  if [[ $exists != true ]]; then
    az storage container-rm create "${storage_args[@]}" --name "$it_container" --output none
  fi
  search_test=$(deployment_output "$foundation" testSearchPrincipalId)
  search_prod=$(deployment_output "$foundation" prodSearchPrincipalId)
  deploy_test=$(deployment_output "$foundation" testDeployPrincipalId)
  deploy_prod=$(deployment_output "$foundation" prodDeployPrincipalId)
  storage_parameters=$(write_parameters storage \
    "storageAccountName=\"$docs_account\"" \
    "allStaffContainer=\"$docs_container\"" \
    "itStaffContainer=\"$it_container\"" \
    "searchPrincipalIds=[\"$search_test\",\"$search_prod\"]" \
    "deployPrincipalIds=[\"$deploy_test\",\"$deploy_prod\"]" \
    "usersGroupId=\"$users_group\"" \
    "itStaffGroupId=\"$it_staff_group\"")
  az deployment group create --subscription "$docs_subscription" --resource-group "$docs_group" \
    --name "it-support-$prefix-storage-access" --template-file infra/existing-storage-access.bicep \
    --parameters "$storage_parameters" --output none
fi

echo 'Configuring GitHub environments and variables...'
for stage in "${stages[@]}"; do
  environment="repos/$repo/environments/$stage"
  # Updating an environment replaces its protection rules, so only do it when something is missing.
  configured=false
  if gh api "$environment" >/dev/null 2>&1; then
    custom=$(ghq api "$environment" --jq .deployment_branch_policy.custom_branch_policies)
    [[ $custom == true ]] && configured=true
    if [[ $stage == prod ]]; then
      rules=$(ghq api "$environment" --jq '.protection_rules[].type')
      if [[ $'\n'$rules$'\n' != *$'\n'required_reviewers$'\n'* || -n $reviewer_requested ]]; then
        configured=false
      fi
    fi
  fi
  if [[ $configured != true ]]; then
    body='"deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}'
    if [[ $stage == prod ]]; then
      body+=",\"reviewers\":[{\"type\":\"User\",\"id\":$reviewer_id}],\"prevent_self_review\":false"
    fi
    printf '{%s}\n' "$body" >"$tmp/environment-$stage.json"
    gh api --method PUT "$environment" --input "$tmp/environment-$stage.json" >/dev/null
  fi
  branches=$(ghq api "$environment/deployment-branch-policies" --jq '.branch_policies[].name')
  if [[ $'\n'$branches$'\n' != *$'\n'main$'\n'* ]]; then
    gh api --method POST "$environment/deployment-branch-policies" -f name=main -f type=branch >/dev/null
  fi

  deploy_client=$(deployment_output "$foundation" "${stage}DeployClientId")
  app_client=$(deployment_output "$entra" "${stage}ClientId")
  variables=(
    "AZURE_CLIENT_ID=$deploy_client"
    "AZURE_TENANT_ID=$tenant"
    "AZURE_SUBSCRIPTION_ID=$subscription"
    "AZURE_LOCATION=$location"
    "RESOURCE_PREFIX=$prefix"
    "CONTAINER_REGISTRY_NAME=$registry"
    "ENTRA_CLIENT_ID=$app_client"
    "USERS_GROUP_ID=$users_group"
    "IT_STAFF_GROUP_ID=$it_staff_group"
    "DOCS_CONTAINER_ALL=$docs_container"
    "DOCS_CONTAINER_IT=$it_container"
    "DOCS_STORAGE_ACCOUNT_ID=$storage_id"
    "ZAMMAD_URL=$zammad_url"
  )
  for pair in "${variables[@]}"; do
    # Values that weren't passed keep whatever the environment already has.
    if [[ -n ${pair#*=} ]]; then
      gh variable set "${pair%%=*}" --env "$stage" --repo "$repo" --body "${pair#*=}" >/dev/null
    fi
  done
  # Logs of a public repository are public, and only secrets are masked there, so identifiers get a secret copy.
  current=$(ghq api --paginate "$environment/variables?per_page=30" --jq '.variables[] | [.name, .value] | @tsv')
  while IFS=$'\t' read -r name value; do
    if [[ " ${masked_names[*]} " == *" $name "* && -n $value ]]; then
      gh secret set "$name" --env "$stage" --repo "$repo" --body "$value" >/dev/null </dev/null
    fi
  done <<<"$current"
  # Protects the hosted Zammad MCP server. Sent on standard input, so it isn't on a command line.
  if ! gh api "$environment/secrets/MCP_HTTP_TOKEN" >/dev/null 2>&1; then
    od -An -N32 -tx1 /dev/urandom | tr -d ' \n' | gh secret set MCP_HTTP_TOKEN --env "$stage" --repo "$repo" >/dev/null
  fi
done
if ! gh api --method PUT "repos/$repo/private-vulnerability-reporting" >/dev/null 2>&1; then
  echo 'Warning: could not enable private vulnerability reporting. Enable it under Settings > Code security.' >&2
fi
# Turns on the dependency graph, which CI's dependency review needs; forks have it off.
if ! gh api --method PUT "repos/$repo/vulnerability-alerts" >/dev/null 2>&1; then
  echo 'Warning: could not enable the dependency graph. Enable it under Settings > Code security.' >&2
fi

cat <<EOF

Done. Next steps:
  1. Add a Zammad API token whose only permission is admin.user to each environment (you are
     prompted, so it isn't saved in history):
       gh secret set ZAMMAD_API_TOKEN --env test --repo $repo
       gh secret set ZAMMAD_API_TOKEN --env prod --repo $repo
     Skip this if you deploy without Zammad.
  2. Add people to the groups $prefix-$suffix-users and $prefix-$suffix-it-staff.
EOF
if [[ $consent != true ]]; then
  echo '  3. Sign-in needs consent: have an administrator rerun this with --grant-admin-consent.'
fi
if [[ $skip_groups == true ]]; then
  echo '  Groups were not assigned to the apps: assign users under Enterprise applications > Users and groups.'
fi
