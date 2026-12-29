// Holds pending ticket confirmations. It sits in a network security perimeter that only admits managed
// identities from this subscription, which also satisfies policies that turn off public network access.
param name string
param perimeterName string
param location string
param tags object
param webPrincipalId string

var tableContributor = '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'

resource account 'Microsoft.Storage/storageAccounts@2026-04-01' = {
  name: name
  location: location
  tags: tags
  kind: 'StorageV2'
  sku: {
    name: 'Standard_LRS'
  }
  properties: {
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    allowCrossTenantReplication: false
    defaultToOAuthAuthentication: true
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    publicNetworkAccess: 'SecuredByPerimeter'
  }

  resource tableService 'tableServices' = {
    name: 'default'

    resource confirmations 'tables' = {
      name: 'confirmations'
    }
  }
}

// The perimeter, with its rule that admits this subscription, comes from foundation.bicep.
resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2026-05-01' existing = {
  name: perimeterName

  resource profile 'profiles' existing = {
    name: 'app'
  }
}

resource association 'Microsoft.Network/networkSecurityPerimeters/resourceAssociations@2026-05-01' = {
  parent: perimeter
  name: 'app-storage'
  properties: {
    accessMode: 'Enforced'
    privateLinkResource: {
      id: account.id
    }
    profile: {
      id: perimeter::profile.id
    }
  }
}

resource webTables 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: account
  name: guid(account.id, webPrincipalId, tableContributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', tableContributor)
    principalId: webPrincipalId
    principalType: 'ServicePrincipal'
  }
}

output id string = account.id
output tableEndpoint string = account.properties.primaryEndpoints.table
