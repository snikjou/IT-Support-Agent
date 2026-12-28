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

resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2026-05-01' = {
  name: perimeterName
  location: location
  tags: tags

  resource profile 'profiles' = {
    name: 'app'

    resource inbound 'accessRules' = {
      name: 'this-subscription'
      properties: {
        direction: 'Inbound'
        subscriptions: [
          { id: subscription().id }
        ]
      }
    }
  }

  resource association 'resourceAssociations' = {
    name: 'app-storage'
    properties: {
      accessMode: 'Enforced'
      privateLinkResource: {
        id: account.id
      }
      profile: {
        id: profile.id
      }
    }
    dependsOn: [profile::inbound]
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
