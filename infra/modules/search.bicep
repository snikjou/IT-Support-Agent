param name string
param location string
param tags object
param identityId string
param projectPrincipalId string

var indexDataReader = '1407120a-92aa-4202-b7e9-c0e197c71c8f'

resource search 'Microsoft.Search/searchServices@2026-11-01' = {
  name: name
  location: location
  tags: tags
  sku: {
    name: 'basic'
  }
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityId}': {}
    }
  }
  properties: {
    replicaCount: 1
    partitionCount: 1
    disableLocalAuth: true
    publicNetworkAccess: 'enabled'
    // The free allowances. Retrieval fails with HTTP 402 when the monthly one is used up.
    semanticSearch: 'free'
    knowledgeRetrieval: 'free'
  }
}

// The agent calls the knowledge base with the project's identity.
resource projectRetrieval 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: search
  name: guid(search.id, projectPrincipalId, indexDataReader)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', indexDataReader)
    principalId: projectPrincipalId
    principalType: 'ServicePrincipal'
  }
}

output name string = search.name
output endpoint string = 'https://${name}.search.windows.net'
