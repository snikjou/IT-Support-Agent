param location string
param tags object
@minLength(3)
param prefix string
@minLength(6)
param suffix string
param environments string[]
param githubSubjectPrefix string

var acrPull = '7f951dda-4ed3-4680-a7ca-43fe172d538d'
var acrPush = '8311e382-0749-4cb8-b61a-304f252e45ec'
var reader = 'acdd72a7-3385-48ef-bd42-f606fba81ae7'
var managedIdentityOperator = 'f1a07417-d97a-45cb-824c-7a7467783830'

resource registry 'Microsoft.ContainerRegistry/registries@2025-11-01' = {
  name: 'cr${replace(prefix, '-', '')}${suffix}'
  location: location
  tags: tags
  sku: {
    name: 'Basic'
  }
  properties: {
    adminUserEnabled: false
    roleAssignmentMode: 'LegacyRegistryPermissions'
  }
}

resource deployIdentities 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = [
  for env in environments: {
    name: 'id-${prefix}-deploy-${env}'
    location: location
    tags: union(tags, { environment: env })
  }
]

// Each deployment identity trusts only its own GitHub environment.
resource githubTrust 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2024-11-30' = [
  for (env, i) in environments: {
    parent: deployIdentities[i]
    name: 'github-${env}'
    properties: {
      issuer: 'https://token.actions.githubusercontent.com'
      subject: '${githubSubjectPrefix}:environment:${env}'
      audiences: [
        'api://AzureADTokenExchange'
      ]
    }
  }
]

resource webIdentities 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = [
  for env in environments: {
    name: 'id-${prefix}-web-${env}'
    location: location
    tags: union(tags, { environment: env })
  }
]

resource searchIdentities 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = [
  for env in environments: {
    name: 'id-${prefix}-search-${env}'
    location: location
    tags: union(tags, { environment: env })
  }
]

resource webPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (env, i) in environments: {
    scope: registry
    name: guid(registry.id, webIdentities[i].id, acrPull)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', acrPull)
      principalId: webIdentities[i].properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

// Only the test deployment builds images; production deploys the digest that test validated.
resource testPush 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in [acrPush, reader]: {
    scope: registry
    name: guid(registry.id, deployIdentities[0].id, role)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
      principalId: deployIdentities[0].properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource attachWeb 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (env, i) in environments: {
    scope: webIdentities[i]
    name: guid(webIdentities[i].id, deployIdentities[i].id, managedIdentityOperator)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', managedIdentityOperator)
      principalId: deployIdentities[i].properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource attachSearch 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for (env, i) in environments: {
    scope: searchIdentities[i]
    name: guid(searchIdentities[i].id, deployIdentities[i].id, managedIdentityOperator)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', managedIdentityOperator)
      principalId: deployIdentities[i].properties.principalId
      principalType: 'ServicePrincipal'
    }
  }
]

output registryName string = registry.name
output deployClientIds string[] = [for i in range(0, length(environments)): deployIdentities[i].properties.clientId]
output deployPrincipalIds string[] = [
  for i in range(0, length(environments)): deployIdentities[i].properties.principalId
]
output webPrincipalIds string[] = [for i in range(0, length(environments)): webIdentities[i].properties.principalId]
output searchPrincipalIds string[] = [
  for i in range(0, length(environments)): searchIdentities[i].properties.principalId
]
