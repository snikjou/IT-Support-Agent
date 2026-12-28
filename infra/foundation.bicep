// Run by scripts/bootstrap, not by the pipeline: it creates the identities the pipeline signs in with.
targetScope = 'subscription'

@description('Azure region for every resource.')
param location string

@description('Short prefix for resource names.')
@minLength(3)
@maxLength(16)
param prefix string

@description('GitHub repository as owner/name.')
param githubRepository string

@description('OIDC subject prefix that GitHub reports for this repository.')
param githubSubjectPrefix string

@description('Days that logs and traces are kept.')
@minValue(30)
@maxValue(730)
param logRetentionDays int = 30

var environments = [
  'test'
  'prod'
]
var tags = {
  createdBy: 'it-support-agent'
  repository: githubRepository
}
var suffix = take(uniqueString(subscription().subscriptionId, toLower(githubRepository)), 6)

// Identities live in a group the pipeline has no rights on, so a deployment can't change who it trusts.
resource sharedGroup 'Microsoft.Resources/resourceGroups@2025-04-01' = {
  name: 'rg-${prefix}-shared'
  location: location
  tags: tags
}

resource environmentGroups 'Microsoft.Resources/resourceGroups@2025-04-01' = [
  for env in environments: {
    name: 'rg-${prefix}-${env}'
    location: location
    tags: union(tags, { environment: env })
  }
]

module shared 'modules/shared.bicep' = {
  name: 'shared'
  scope: sharedGroup
  params: {
    location: location
    tags: tags
    prefix: prefix
    suffix: suffix
    environments: environments
    githubSubjectPrefix: githubSubjectPrefix
  }
}

module environment 'modules/environment.bicep' = [
  for (env, i) in environments: {
    name: 'environment-${env}'
    // Scoped by name: scope: environmentGroups[i] compiles to an invalid copyIndex() in the outputs.
    scope: resourceGroup('rg-${prefix}-${env}')
    dependsOn: [environmentGroups]
    params: {
      location: location
      tags: union(tags, { environment: env })
      prefix: prefix
      env: env
      deployPrincipalId: shared.outputs.deployPrincipalIds[i]
      logRetentionDays: logRetentionDays
    }
  }
]

output suffix string = suffix
output registryName string = shared.outputs.registryName
output testDeployClientId string = shared.outputs.deployClientIds[0]
output prodDeployClientId string = shared.outputs.deployClientIds[1]
output testDeployPrincipalId string = shared.outputs.deployPrincipalIds[0]
output prodDeployPrincipalId string = shared.outputs.deployPrincipalIds[1]
output testWebPrincipalId string = shared.outputs.webPrincipalIds[0]
output prodWebPrincipalId string = shared.outputs.webPrincipalIds[1]
output testSearchPrincipalId string = shared.outputs.searchPrincipalIds[0]
output prodSearchPrincipalId string = shared.outputs.searchPrincipalIds[1]
output testDefaultDomain string = environment[0].outputs.defaultDomain
output prodDefaultDomain string = environment[1].outputs.defaultDomain
