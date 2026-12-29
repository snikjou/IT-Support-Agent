param location string
param tags object
param prefix string
param env string
param deployPrincipalId string
param logRetentionDays int

var contributor = 'b24988ac-6180-42a0-ab88-20f7382dd24c'
var rbacAdministrator = 'f58310d9-a9f6-439a-9e8d-f62e7b41a168'

// Data-plane roles the pipeline needs itself: agents, knowledge objects and sample documents.
var deployDataRoles = [
  '53ca6127-db72-4b80-b1b0-d745d6d5456d' // Foundry User
  '7ca78c08-252a-4471-8644-bb5ff32d4ba0' // Search Service Contributor
  'ba92f5b4-2d11-453d-a403-e96b0029c9fe' // Storage Blob Data Contributor
]

// The only roles the pipeline may assign, and only to groups and service principals.
var delegableRoles = [
  '1407120a-92aa-4202-b7e9-c0e197c71c8f' // Search Index Data Reader
  'a97b65f3-24c7-4388-baec-2e87135dc908' // Cognitive Services User
  '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd' // Cognitive Services OpenAI User
  '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1' // Storage Blob Data Reader
  '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3' // Storage Table Data Contributor
  '3913510d-42f4-4e42-8a64-420c390055eb' // Monitoring Metrics Publisher
  'eed3b665-ab3a-47b6-8f48-c9382fb1dad6' // Foundry Agent Consumer
]
var roleSet = '{${join(delegableRoles, ', ')}}'
var principalTypes = '{\'ServicePrincipal\', \'Group\'}'
var writeCondition = '((!(ActionMatches{\'Microsoft.Authorization/roleAssignments/write\'})) OR (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals ${roleSet} AND @Request[Microsoft.Authorization/roleAssignments:PrincipalType] ForAnyOfAnyValues:StringEqualsIgnoreCase ${principalTypes}))'
var deleteCondition = '((!(ActionMatches{\'Microsoft.Authorization/roleAssignments/delete\'})) OR (@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals ${roleSet} AND @Resource[Microsoft.Authorization/roleAssignments:PrincipalType] ForAnyOfAnyValues:StringEqualsIgnoreCase ${principalTypes}))'

resource workspace 'Microsoft.OperationalInsights/workspaces@2025-07-01' = {
  name: 'log-${prefix}-${env}'
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: logRetentionDays
    features: {
      disableLocalAuth: true
      // Reading logs and traces takes a role on the workspace, not just on a resource that logs to it.
      enableLogAccessUsingOnlyResourcePermissions: false
    }
  }
}

// 'azure-monitor' plus a diagnostic setting avoids handing the workspace key to Container Apps.
resource containerEnvironment 'Microsoft.App/managedEnvironments@2026-01-01' = {
  name: 'cae-${prefix}-${env}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: containerEnvironment
  name: 'to-log-analytics'
  properties: {
    workspaceId: workspace.id
    logs: [
      {
        categoryGroup: 'allLogs'
        enabled: true
      }
    ]
  }
}

// Perimeter for the confirmations storage account. Bootstrap creates it, because a rule that admits this
// subscription needs a subscription-level permission that the pipeline doesn't have.
resource perimeter 'Microsoft.Network/networkSecurityPerimeters@2026-05-01' = {
  name: 'nsp-${prefix}-${env}'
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
}

resource deployContributor 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, deployPrincipalId, contributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', contributor)
    principalId: deployPrincipalId
    principalType: 'ServicePrincipal'
  }
}

resource deployDataAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in deployDataRoles: {
    name: guid(resourceGroup().id, deployPrincipalId, role)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
      principalId: deployPrincipalId
      principalType: 'ServicePrincipal'
    }
  }
]

resource deployRoleAdmin 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, deployPrincipalId, rbacAdministrator)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', rbacAdministrator)
    principalId: deployPrincipalId
    principalType: 'ServicePrincipal'
    conditionVersion: '2.0'
    condition: '${writeCondition} AND ${deleteCondition}'
  }
}

output defaultDomain string = containerEnvironment.properties.defaultDomain
