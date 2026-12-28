// Run by scripts/bootstrap, only when you allow changes to your existing storage account.
targetScope = 'resourceGroup'

param storageAccountName string
param allStaffContainer string
param itStaffContainer string
param searchPrincipalIds string[]
param deployPrincipalIds string[]
param usersGroupId string
param itStaffGroupId string

var reader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'acdd72a7-3385-48ef-bd42-f606fba81ae7')
var blobReaderId = '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'
var blobReader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', blobReaderId)

resource account 'Microsoft.Storage/storageAccounts@2026-04-01' existing = {
  name: storageAccountName

  resource blobService 'blobServices' existing = {
    name: 'default'

    resource allStaff 'containers' existing = {
      name: allStaffContainer
    }

    resource itStaff 'containers' existing = {
      name: itStaffContainer
    }
  }
}

// Lets the pipeline check settings such as hierarchical namespace. No data access.
resource deployRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in deployPrincipalIds: {
    scope: account
    name: guid(account.id, principalId, 'reader')
    properties: {
      roleDefinitionId: reader
      principalId: principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource searchAllStaff 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in searchPrincipalIds: {
    scope: account::blobService::allStaff
    name: guid(account.id, allStaffContainer, principalId, blobReaderId)
    properties: {
      roleDefinitionId: blobReader
      principalId: principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource searchItStaff 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for principalId in searchPrincipalIds: {
    scope: account::blobService::itStaff
    name: guid(account.id, itStaffContainer, principalId, blobReaderId)
    properties: {
      roleDefinitionId: blobReader
      principalId: principalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource usersAllStaff 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: account::blobService::allStaff
  name: guid(account.id, allStaffContainer, usersGroupId, blobReaderId)
  properties: {
    roleDefinitionId: blobReader
    principalId: usersGroupId
    principalType: 'Group'
  }
}

resource itStaffAllStaff 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: account::blobService::allStaff
  name: guid(account.id, allStaffContainer, itStaffGroupId, blobReaderId)
  properties: {
    roleDefinitionId: blobReader
    principalId: itStaffGroupId
    principalType: 'Group'
  }
}

resource itStaffItStaff 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: account::blobService::itStaff
  name: guid(account.id, itStaffContainer, itStaffGroupId, blobReaderId)
  properties: {
    roleDefinitionId: blobReader
    principalId: itStaffGroupId
    principalType: 'Group'
  }
}
