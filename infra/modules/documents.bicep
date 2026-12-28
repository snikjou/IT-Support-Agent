// Storage for the fictional sample documents, used when no existing storage account is given. Users open source
// links with their own token, so it can't sit behind a perimeter that only admits managed identities.
param name string
param location string
param tags object
param allStaffContainer string
param itStaffContainer string
param searchPrincipalId string
param usersGroupId string
param itStaffGroupId string

var blobReader = '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'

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
    publicNetworkAccess: 'Enabled'
  }

  resource blobService 'blobServices' = {
    name: 'default'
    properties: {
      deleteRetentionPolicy: {
        enabled: true
        days: 7
      }
    }

    resource allStaff 'containers' = {
      name: allStaffContainer
    }

    resource itStaff 'containers' = {
      name: itStaffContainer
    }
  }
}

var allStaffReaders = [
  { principalId: searchPrincipalId, principalType: 'ServicePrincipal' }
  { principalId: usersGroupId, principalType: 'Group' }
  { principalId: itStaffGroupId, principalType: 'Group' }
]
var itStaffReaders = [
  { principalId: searchPrincipalId, principalType: 'ServicePrincipal' }
  { principalId: itStaffGroupId, principalType: 'Group' }
]

// Container-level read access is what rbacScope filtering checks for each user.
resource allStaffAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for reader in allStaffReaders: {
    scope: account::blobService::allStaff
    name: guid(account.id, allStaffContainer, reader.principalId, blobReader)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobReader)
      principalId: reader.principalId
      principalType: reader.principalType
    }
  }
]

resource itStaffAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for reader in itStaffReaders: {
    scope: account::blobService::itStaff
    name: guid(account.id, itStaffContainer, reader.principalId, blobReader)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobReader)
      principalId: reader.principalId
      principalType: reader.principalType
    }
  }
]

output id string = account.id
// Organization policies can turn this off, which breaks indexing and source links.
output publicNetworkAccess string = account.properties.publicNetworkAccess
