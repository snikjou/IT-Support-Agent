#Requires -Version 5.1
<#
.SYNOPSIS
Prepares your Azure subscription, Entra ID tenant and GitHub repository for deployment.

.DESCRIPTION
Run once before the first deployment, from a clone of your fork. Safe to rerun: it only creates
what is missing and updates what differs. It never reads your Zammad API token.
Requires Azure CLI and GitHub CLI, both signed in. See README.md for the permissions needed.

.EXAMPLE
./scripts/bootstrap.ps1 -SubscriptionId <id> -Location eastus -Plan

.EXAMPLE
./scripts/bootstrap.ps1 -SubscriptionId <id> -Location eastus -GrantAdminConsent

.EXAMPLE
./scripts/bootstrap.ps1 -SubscriptionId <id> -Location eastus -Cleanup -Plan
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string] $SubscriptionId,
    [Parameter(Mandatory = $true)][string] $Location,
    # owner/name; defaults to the origin remote
    [string] $Repository,
    [string] $Prefix = 'itsupport',
    # Resource ID of an existing storage account; leave empty to let the deployment create one
    [string] $DocsStorageAccountId,
    [string] $DocsContainer = 'policies-and-operational-procedures',
    [string] $ItDocsContainer = 'it-staff-documents',
    # Address of your Zammad site; leave empty to deploy without ticket tools
    [string] $ZammadUrl,
    # GitHub user who approves production; defaults to you
    [string] $ProdReviewer,
    # Days that logs and traces are kept
    [ValidateRange(30, 730)][int] $LogRetentionDays = 30,
    [switch] $GrantAdminConsent,
    # Allows creating the IT-staff container and adding role assignments on your existing storage account
    [switch] $GrantExistingStorageAccess,
    [switch] $SkipGroupAssignment,
    # Removes what this script created outside the environment resource groups, after the Destroy workflow
    [switch] $Cleanup,
    [switch] $Plan,
    [switch] $Yes
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0

$providers = @(
    'Microsoft.App', 'Microsoft.CognitiveServices', 'Microsoft.ContainerRegistry', 'Microsoft.Insights',
    'Microsoft.ManagedIdentity', 'Microsoft.Network', 'Microsoft.OperationalInsights', 'Microsoft.Search',
    'Microsoft.Storage'
)
# Resource apps whose delegated permissions the web app requests.
$resourceApps = @('880da380-985e-4198-81b9-e05b1cc53158', 'e406a681-f3d4-42a8-90b6-c2b029497af1')
# Variables that identify your tenant or resources. Each also becomes a secret, so workflow logs mask it.
$maskedNames = @(
    'AZURE_CLIENT_ID', 'AZURE_TENANT_ID', 'AZURE_SUBSCRIPTION_ID', 'CONTAINER_REGISTRY_NAME', 'ENTRA_CLIENT_ID',
    'USERS_GROUP_ID', 'IT_STAFF_GROUP_ID', 'DOCS_STORAGE_ACCOUNT_ID', 'ZAMMAD_URL'
)
$stages = @('test', 'prod')

function Invoke-Az {
    $output = & az @args
    if ($LASTEXITCODE -ne 0) { throw "az $($args -join ' ') failed with exit code $LASTEXITCODE" }
    return ($output | Out-String).Trim()
}

function Invoke-Gh {
    $output = & gh @args
    if ($LASTEXITCODE -ne 0) { throw "gh $($args -join ' ') failed with exit code $LASTEXITCODE" }
    return ($output | Out-String).Trim()
}

# For calls where failure is an expected answer: returns $false instead of stopping.
function Test-Cli([string] $Tool, [string[]] $Arguments) {
    $ErrorActionPreference = 'Continue'
    & $Tool @Arguments > $null 2> $null
    return $LASTEXITCODE -eq 0
}

function Get-RandomToken {
    $bytes = New-Object byte[] 32
    $generator = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($bytes) } finally { $generator.Dispose() }
    return -join ($bytes | ForEach-Object { $_.ToString('x2') })
}

function Assert-Match([string] $Name, [string] $Value, [string] $Pattern) {
    if ($Value -notmatch $Pattern) { throw "Invalid value for $Name." }
}

function Write-Json([string] $Name, $Value) {
    $path = "$tmp/$Name.json"
    [IO.File]::WriteAllText((Join-Path $root $path), (ConvertTo-Json $Value -Depth 10))
    return $path
}

function Write-ParameterFile([string] $Name, [hashtable] $Values) {
    $parameters = [ordered]@{}
    foreach ($key in ($Values.Keys | Sort-Object)) { $parameters[$key] = @{ value = $Values[$key] } }
    $path = Write-Json $Name ([ordered]@{
            '$schema'      = 'https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#'
            contentVersion = '1.0.0.0'
            parameters     = $parameters
        })
    return "@$path"
}

function Get-Output([string] $Deployment, [string] $Name) {
    return Invoke-Az deployment sub show --subscription $SubscriptionId --name $Deployment --query "properties.outputs.$Name.value" --output tsv
}

# The resource groups with this prefix that exist. Stops if another repository owns one.
function Get-OwnGroup {
    foreach ($name in "rg-$Prefix-shared", "rg-$Prefix-test", "rg-$Prefix-prod") {
        if ((Invoke-Az group exists --subscription $SubscriptionId --name $name) -eq 'true') {
            $owner = Invoke-Az group show --subscription $SubscriptionId --name $name --query tags.repository --output tsv
            if ($owner -ne $Repository) { throw "Resource group $name already exists and doesn't belong to this repository. Choose another -Prefix." }
            $name
        }
    }
}

function Test-Deployment([string] $Name) {
    return Test-Cli 'az' @('deployment', 'sub', 'show', '--subscription', $SubscriptionId, '--name', $Name)
}

# Removes what this script created. The environment resource groups are deleted by the Destroy workflow.
function Invoke-Cleanup {
    $foundation = "it-support-$Prefix-foundation-$Location"
    $entra = "it-support-$Prefix-entra-$Location"
    if (-not (Test-Deployment $foundation)) { throw "No bootstrap with prefix $Prefix in $Location was found. Check -Prefix and -Location." }
    $owner = Invoke-Az deployment sub show --subscription $SubscriptionId --name $foundation --query properties.parameters.githubRepository.value --output tsv
    if ($owner -ne $Repository) { throw "The bootstrap with prefix $Prefix belongs to another repository. Nothing was changed." }
    $existing = @(Get-OwnGroup)
    if ($existing -contains "rg-$Prefix-test" -or $existing -contains "rg-$Prefix-prod") {
        throw 'Run the Destroy workflow for test and prod first. Nothing was changed.'
    }

    $storage = $DocsStorageAccountId
    if (-not $storage -and (Test-Cli 'gh' @('variable', 'get', 'DOCS_STORAGE_ACCOUNT_ID', '--env', 'test', '--repo', $Repository))) {
        $storage = Invoke-Gh variable get DOCS_STORAGE_ACCOUNT_ID --env test --repo $Repository
    }
    $apps = @(); $groups = @()
    if (Test-Deployment $entra) {
        $apps = @('testClientId', 'prodClientId' | ForEach-Object { Get-Output $entra $_ } | Where-Object { $_ })
        $groups = @('usersGroupId', 'itStaffGroupId' | ForEach-Object { Get-Output $entra $_ } | Where-Object { $_ })
    }
    if ($apps.Count -lt 2 -or $groups.Count -lt 2) {
        Write-Warning "Some Entra object IDs couldn't be read. Look for app registrations and groups named with '$Prefix-' and delete them by hand."
    }
    $principals = @(foreach ($stage in $stages) {
            Get-Output $foundation "${stage}SearchPrincipalId"
            Get-Output $foundation "${stage}DeployPrincipalId"
        }) + $groups

    $assignments = @()
    if ($storage) {
        $docsSubscription = $storage.Split('/')[2]
        $lines = (Invoke-Az role assignment list --all --subscription $docsSubscription --query '[].[principalId, id]' --output tsv) -split "`r?`n"
        $assignments = @(foreach ($line in $lines) {
                $principal, $id = $line -split "`t", 2
                if ($id -and $principals -contains $principal -and $id.StartsWith("$storage/", [StringComparison]::OrdinalIgnoreCase)) { $id }
            })
    }
    $apps = @($apps | Where-Object { Test-Cli 'az' @('ad', 'app', 'show', '--id', $_) })
    $groups = @($groups | Where-Object { Test-Cli 'az' @('ad', 'group', 'show', '--group', $_) })
    $environments = @($stages | Where-Object { Test-Cli 'gh' @('api', "repos/$Repository/environments/$_") })
    $shared = @($existing | Where-Object { $_ -eq "rg-$Prefix-shared" })

    Write-Host @"

Removes what bootstrap created for $Repository with prefix ${Prefix}:
  Storage: $($assignments.Count) role assignments on your storage account (the account and its documents stay)
  Entra:   $($apps.Count) app registrations and $($groups.Count) groups
  Azure:   $($shared.Count) shared resource group, with the identities and container images
  GitHub:  $($environments.Count) environments, with their variables and secrets

"@
    if ($Plan) { Write-Host 'Plan only: nothing was changed.'; return }
    if (-not $Yes) {
        if ((Read-Host "Type $Prefix to delete these") -cne $Prefix) { Write-Host 'Cancelled.'; return }
    }

    foreach ($id in $assignments) { Invoke-Az role assignment delete --subscription $docsSubscription --ids $id | Out-Null }
    foreach ($id in $apps) { Invoke-Az ad app delete --id $id | Out-Null }
    foreach ($id in $groups) { Invoke-Az ad group delete --group $id | Out-Null }
    foreach ($name in $shared) { Invoke-Az group delete --subscription $SubscriptionId --name $name --yes | Out-Null }
    foreach ($stage in $environments) { Invoke-Gh api --method DELETE "repos/$Repository/environments/$stage" | Out-Null }

    Write-Host @"
Done. Also:
  - If you used Zammad, revoke the API token you created for this agent.
  - Deleted app registrations keep their names for 30 days. To bootstrap again with the same prefix
    sooner, delete them permanently (Entra ID > App registrations > Deleted applications).
"@
}

$Location = $Location.ToLowerInvariant()
$guid = '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$'
Assert-Match 'SubscriptionId' $SubscriptionId $guid
Assert-Match 'Location' $Location '^[a-z0-9]+$'
if ($Prefix -cnotmatch '^[a-z][a-z0-9-]{1,14}[a-z0-9]$') { throw 'Invalid value for Prefix: 3-16 lowercase letters, digits or hyphens.' }
foreach ($container in $DocsContainer, $ItDocsContainer) {
    if ($container -cnotmatch '^[a-z0-9](-?[a-z0-9])+$' -or $container.Length -lt 3 -or $container.Length -gt 63) {
        throw "Invalid container name: $container."
    }
}
if ($DocsContainer -eq $ItDocsContainer) { throw 'DocsContainer and ItDocsContainer must differ.' }
if ($ZammadUrl) { Assert-Match 'ZammadUrl' $ZammadUrl '^https://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~/-]*)?$' }
if ($ProdReviewer) { Assert-Match 'ProdReviewer' $ProdReviewer '^[A-Za-z0-9-]{1,39}$' }
if ($DocsStorageAccountId) {
    Assert-Match 'DocsStorageAccountId' $DocsStorageAccountId '^/subscriptions/[0-9a-fA-F-]{36}/resourceGroups/[A-Za-z0-9._()-]+/providers/Microsoft\.Storage/storageAccounts/[a-z0-9]{3,24}$'
}
if ($GrantExistingStorageAccess -and -not $DocsStorageAccountId) { throw 'GrantExistingStorageAccess needs DocsStorageAccountId.' }

foreach ($tool in 'az', 'gh', 'git') {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed or not on PATH." }
}

$root = Split-Path -Parent $PSScriptRoot
$tmp = ".bootstrap/$PID"
Push-Location $root
$previousSubscription = $null
try {
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null

    $tenantId = Invoke-Az account show --subscription $SubscriptionId --query tenantId --output tsv
    $subscriptionName = Invoke-Az account show --subscription $SubscriptionId --query name --output tsv

    if (-not $Repository) {
        $origin = (& git remote get-url origin | Out-String).Trim()
        if ($origin -notmatch 'github\.com[:/]([^/]+/[^/]+?)(\.git)?/?$') { throw 'Could not read the repository from the origin remote. Pass -Repository owner/name.' }
        $Repository = $Matches[1]
    }
    Assert-Match 'Repository' $Repository '^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$'
    $Repository = Invoke-Gh repo view $Repository --json nameWithOwner --jq '.nameWithOwner'
    if ((Invoke-Gh repo view $Repository --json viewerPermission --jq '.viewerPermission') -ne 'ADMIN') {
        throw "You need admin access to $Repository. Check 'gh auth status'."
    }
    if ($Cleanup) {
        # Entra commands act in the current subscription's tenant.
        $previousSubscription = Invoke-Az account show --query id --output tsv
        Invoke-Az account set --subscription $SubscriptionId | Out-Null
        Invoke-Cleanup
        return
    }
    if ((Invoke-Gh api "repos/$Repository/actions/oidc/customization/sub" --jq '.use_default') -ne 'true') {
        throw "$Repository uses a custom OIDC subject template, which this script doesn't support."
    }
    $subjectPrefix = Invoke-Gh api "repos/$Repository/actions/oidc/customization/sub" --jq '.sub_claim_prefix'
    if (-not $subjectPrefix) { $subjectPrefix = "repo:$Repository" }
    if ((Invoke-Gh api "repos/$Repository/actions/permissions" --jq '.enabled') -ne 'true') {
        Write-Warning "GitHub Actions is disabled. Enable it on the repository's Actions tab before deploying."
    }
    if (-not $ProdReviewer) { $ProdReviewer = Invoke-Gh api user --jq '.login' }
    $reviewerId = Invoke-Gh api "users/$ProdReviewer" --jq '.id'

    $null = Get-OwnGroup

    $storageNote = 'none (the deployment creates one with fictional sample documents)'
    if ($DocsStorageAccountId) {
        $parts = $DocsStorageAccountId.Split('/')
        $docsSubscription = $parts[2]
        $docsGroup = $parts[4]
        $docsAccount = $parts[8]
        if ((Invoke-Az account show --subscription $docsSubscription --query tenantId --output tsv) -ne $tenantId) {
            throw 'The storage account must be in the same Entra tenant as the subscription.'
        }
        $hns = Invoke-Az storage account show --subscription $docsSubscription --resource-group $docsGroup --name $docsAccount --query isHnsEnabled --output tsv
        if ($hns -eq 'true') { $kind = 'ADLS Gen2 (hierarchical namespace on)' }
        else { $kind = 'Standard Blob: permissions are per container only, so use one container per audience' }
        $change = 'no change'
        if ($GrantExistingStorageAccess) { $change = "create container $ItDocsContainer if missing and add read role assignments" }
        $storageNote = "$docsAccount ($kind); $change"
    }

    $consentNote = 'no (an administrator must grant it before anyone can sign in)'
    if ($GrantAdminConsent) { $consentNote = 'yes' }
    Write-Host @"

Subscription:     $subscriptionName ($SubscriptionId)
Tenant:           $tenantId
Region:           $Location
Repository:       $Repository
Existing storage: $storageNote
Admin consent:    $consentNote

Creates or updates:
  Azure:  rg-$Prefix-shared, rg-$Prefix-test, rg-$Prefix-prod, identities, role assignments, a
          container registry, Log Analytics, Container Apps environments and network security perimeters
  Entra:  app registrations for test and prod (no client secret), a users group and an IT staff group
  GitHub: environments test and prod (prod approver: $ProdReviewer, unless one is already set),
          environment variables, a random token for the Zammad MCP server, private vulnerability
          reporting, dependency graph and Dependabot alerts

"@

    $foundationParameters = Write-ParameterFile 'foundation' @{
        location            = $Location
        prefix              = $Prefix
        githubRepository    = $Repository
        githubSubjectPrefix = $subjectPrefix
        logRetentionDays    = $LogRetentionDays
    }

    if ($Plan) {
        & az deployment sub what-if --subscription $SubscriptionId --location $Location --template-file infra/foundation.bicep --parameters $foundationParameters
        if ($LASTEXITCODE -ne 0) { throw 'What-if failed.' }
        Write-Host 'Plan only: nothing was changed. Entra and GitHub changes are not covered by what-if.'
        return
    }
    if (-not $Yes) {
        if ((Read-Host 'Proceed? (y/N)') -notmatch '^[yY]') { Write-Host 'Cancelled.'; return }
    }

    $previousSubscription = Invoke-Az account show --query id --output tsv
    Invoke-Az account set --subscription $SubscriptionId | Out-Null

    foreach ($namespace in $providers) {
        if ((Invoke-Az provider show --namespace $namespace --query registrationState --output tsv) -ne 'Registered') {
            Write-Host "Registering $namespace..."
            Invoke-Az provider register --namespace $namespace --wait | Out-Null
        }
    }

    Write-Host 'Deploying the Azure foundation...'
    $foundation = "it-support-$Prefix-foundation-$Location"
    Invoke-Az deployment sub create --subscription $SubscriptionId --name $foundation --location $Location --template-file infra/foundation.bicep --parameters $foundationParameters --output none | Out-Null
    $suffix = Get-Output $foundation 'suffix'
    $registry = Get-Output $foundation 'registryName'
    $deployClient = @{}; $deployPrincipal = @{}; $webPrincipal = @{}; $searchPrincipal = @{}; $domain = @{}
    foreach ($stage in $stages) {
        $deployClient[$stage] = Get-Output $foundation "${stage}DeployClientId"
        $deployPrincipal[$stage] = Get-Output $foundation "${stage}DeployPrincipalId"
        $webPrincipal[$stage] = Get-Output $foundation "${stage}WebPrincipalId"
        $searchPrincipal[$stage] = Get-Output $foundation "${stage}SearchPrincipalId"
        $domain[$stage] = Get-Output $foundation "${stage}DefaultDomain"
    }

    foreach ($appId in $resourceApps) {
        if (-not (Test-Cli 'az' @('ad', 'sp', 'show', '--id', $appId))) {
            Invoke-Az ad sp create --id $appId --output none | Out-Null
        }
    }

    Write-Host 'Creating the Entra app registrations and groups...'
    $environments = @(foreach ($stage in $stages) {
            [ordered]@{
                name           = $stage
                redirectUri    = "https://ca-$Prefix-$stage.$($domain[$stage])/auth/callback"
                webPrincipalId = $webPrincipal[$stage]
            }
        })
    $entraParameters = Write-ParameterFile 'entra' @{
        prefix             = $Prefix
        suffix             = $suffix
        environments       = $environments
        grantAdminConsent  = $GrantAdminConsent.IsPresent
        assignGroupsToApps = -not $SkipGroupAssignment.IsPresent
    }
    $entra = "it-support-$Prefix-entra-$Location"
    try {
        Invoke-Az deployment sub create --subscription $SubscriptionId --name $entra --location $Location --template-file infra/entra.bicep --parameters $entraParameters --output none | Out-Null
    }
    catch {
        Write-Warning 'The Entra deployment failed. New objects can take a minute to replicate, so try again. Assigning groups to apps needs Entra ID P1: without it, rerun with -SkipGroupAssignment.'
        throw
    }
    $appClient = @{ test = (Get-Output $entra 'testClientId'); prod = (Get-Output $entra 'prodClientId') }
    $usersGroup = Get-Output $entra 'usersGroupId'
    $itStaffGroup = Get-Output $entra 'itStaffGroupId'

    if ($GrantExistingStorageAccess) {
        Write-Host 'Granting read access on the existing storage account...'
        $storageArguments = @('--subscription', $docsSubscription, '--resource-group', $docsGroup, '--storage-account', $docsAccount)
        if ((Invoke-Az storage container-rm exists @storageArguments --name $DocsContainer --query exists --output tsv) -ne 'true') {
            throw "Container $DocsContainer doesn't exist in $docsAccount."
        }
        if ((Invoke-Az storage container-rm exists @storageArguments --name $ItDocsContainer --query exists --output tsv) -ne 'true') {
            Invoke-Az storage container-rm create @storageArguments --name $ItDocsContainer --output none | Out-Null
        }
        $storageParameters = Write-ParameterFile 'storage' @{
            storageAccountName = $docsAccount
            allStaffContainer  = $DocsContainer
            itStaffContainer   = $ItDocsContainer
            searchPrincipalIds = @($searchPrincipal['test'], $searchPrincipal['prod'])
            deployPrincipalIds = @($deployPrincipal['test'], $deployPrincipal['prod'])
            usersGroupId       = $usersGroup
            itStaffGroupId     = $itStaffGroup
        }
        Invoke-Az deployment group create --subscription $docsSubscription --resource-group $docsGroup --name "it-support-$Prefix-storage-access" --template-file infra/existing-storage-access.bicep --parameters $storageParameters --output none | Out-Null
    }

    Write-Host 'Configuring GitHub environments and variables...'
    foreach ($stage in $stages) {
        $environment = "repos/$Repository/environments/$stage"
        # Updating an environment replaces its protection rules, so only do it when something is missing.
        $configured = $false
        if (Test-Cli 'gh' @('api', $environment)) {
            $configured = (Invoke-Gh api $environment --jq '.deployment_branch_policy.custom_branch_policies') -eq 'true'
            if ($stage -eq 'prod') {
                $rules = (Invoke-Gh api $environment --jq '.protection_rules[].type') -split "`r?`n"
                $configured = $configured -and ($rules -contains 'required_reviewers') -and -not $PSBoundParameters.ContainsKey('ProdReviewer')
            }
        }
        if (-not $configured) {
            $settings = [ordered]@{ deployment_branch_policy = [ordered]@{ protected_branches = $false; custom_branch_policies = $true } }
            if ($stage -eq 'prod') {
                $settings['reviewers'] = @([ordered]@{ type = 'User'; id = [long] $reviewerId })
                $settings['prevent_self_review'] = $false
            }
            $body = Write-Json "environment-$stage" $settings
            Invoke-Gh api --method PUT $environment --input $body | Out-Null
        }
        $branches = (Invoke-Gh api "$environment/deployment-branch-policies" --jq '.branch_policies[].name') -split "`r?`n"
        if ($branches -notcontains 'main') {
            Invoke-Gh api --method POST "$environment/deployment-branch-policies" -f name=main -f type=branch | Out-Null
        }

        $variables = [ordered]@{
            AZURE_CLIENT_ID         = $deployClient[$stage]
            AZURE_TENANT_ID         = $tenantId
            AZURE_SUBSCRIPTION_ID   = $SubscriptionId
            AZURE_LOCATION          = $Location
            RESOURCE_PREFIX         = $Prefix
            CONTAINER_REGISTRY_NAME = $registry
            ENTRA_CLIENT_ID         = $appClient[$stage]
            USERS_GROUP_ID          = $usersGroup
            IT_STAFF_GROUP_ID       = $itStaffGroup
            DOCS_CONTAINER_ALL      = $DocsContainer
            DOCS_CONTAINER_IT       = $ItDocsContainer
            DOCS_STORAGE_ACCOUNT_ID = $DocsStorageAccountId
            ZAMMAD_URL              = $ZammadUrl
        }
        foreach ($name in $variables.Keys) {
            # Values that weren't passed keep whatever the environment already has.
            if ($variables[$name]) { Invoke-Gh variable set $name --env $stage --repo $Repository --body $variables[$name] | Out-Null }
        }
        # Logs of a public repository are public, and only secrets are masked there, so identifiers get a secret copy.
        $current = (Invoke-Gh api --paginate "$environment/variables?per_page=30" --jq '.variables[] | [.name, .value] | @tsv') -split "`r?`n"
        foreach ($line in $current) {
            $name, $value = $line -split "`t", 2
            if ($maskedNames -contains $name -and $value) { Invoke-Gh secret set $name --env $stage --repo $Repository --body $value | Out-Null }
        }
        # Protects the hosted Zammad MCP server. Passed in a file, so it isn't on a command line. Not piped,
        # because Windows PowerShell can prepend a byte-order mark to standard input.
        if (-not (Test-Cli 'gh' @('api', "$environment/secrets/MCP_HTTP_TOKEN"))) {
            $secretFile = "$tmp/mcp.env"
            [IO.File]::WriteAllText((Join-Path $root $secretFile), "MCP_HTTP_TOKEN=$(Get-RandomToken)`n")
            Invoke-Gh secret set --env $stage --repo $Repository --env-file $secretFile | Out-Null
            Remove-Item $secretFile
        }
    }
    if (-not (Test-Cli 'gh' @('api', '--method', 'PUT', "repos/$Repository/private-vulnerability-reporting"))) {
        Write-Warning 'Could not enable private vulnerability reporting. Enable it under Settings > Code security.'
    }
    # Turns on the dependency graph, which CI's dependency review needs; forks have it off.
    if (-not (Test-Cli 'gh' @('api', '--method', 'PUT', "repos/$Repository/vulnerability-alerts"))) {
        Write-Warning 'Could not enable the dependency graph. Enable it under Settings > Code security.'
    }

    Write-Host @"

Done. Next steps:
  1. Add a Zammad API token whose only permission is admin.user to each environment (you are
     prompted, so it isn't saved in history):
       gh secret set ZAMMAD_API_TOKEN --env test --repo $Repository
       gh secret set ZAMMAD_API_TOKEN --env prod --repo $Repository
     Skip this if you deploy without Zammad.
  2. Add people to the groups $Prefix-$suffix-users and $Prefix-$suffix-it-staff.
"@
    if (-not $GrantAdminConsent) { Write-Host "  3. Sign-in needs consent: have an administrator rerun this with -GrantAdminConsent." }
    if ($SkipGroupAssignment) { Write-Host '  Groups were not assigned to the apps: assign users under Enterprise applications > Users and groups.' }
}
finally {
    if ($previousSubscription) { & az account set --subscription $previousSubscription }
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tmp
    Pop-Location
}
