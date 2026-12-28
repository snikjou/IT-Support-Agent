// Run by scripts/bootstrap after foundation.bicep. Creates the Entra objects through Microsoft Graph.
extension microsoftGraphV1

targetScope = 'subscription'

@description('Short prefix for names.')
param prefix string

@description('Suffix output by foundation.bicep.')
param suffix string

@description('One entry per environment: name, redirectUri and webPrincipalId.')
param environments {
  name: string
  redirectUri: string
  webPrincipalId: string
}[]

@description('Grant tenant-wide admin consent for the delegated permissions.')
param grantAdminConsent bool = false

@description('Assign the groups to the apps. Needs Microsoft Entra ID P1 or higher.')
param assignGroupsToApps bool = true

var namePrefix = '${prefix}-${suffix}'
var userImpersonation = 'user_impersonation'
var signInScopes = [
  'openid'
  'profile'
  'offline_access'
]

resource foundryApi 'Microsoft.Graph/servicePrincipals@v1.0' existing = {
  appId: '18a66f5f-dbdf-4c17-9dd7-1634712a9cbe' // https://ai.azure.com
}

resource storageApi 'Microsoft.Graph/servicePrincipals@v1.0' existing = {
  appId: 'e406a681-f3d4-42a8-90b6-c2b029497af1' // Azure Storage
}

resource graphApi 'Microsoft.Graph/servicePrincipals@v1.0' existing = {
  appId: '00000003-0000-0000-c000-000000000000' // Microsoft Graph
}

resource usersGroup 'Microsoft.Graph/groups@v1.0' = {
  uniqueName: '${namePrefix}-users'
  displayName: '${namePrefix}-users'
  mailNickname: '${namePrefix}-users'
  mailEnabled: false
  securityEnabled: true
}

resource itStaffGroup 'Microsoft.Graph/groups@v1.0' = {
  uniqueName: '${namePrefix}-it-staff'
  displayName: '${namePrefix}-it-staff'
  mailNickname: '${namePrefix}-it-staff'
  mailEnabled: false
  securityEnabled: true
}

// One registration per environment, so test's identity can't act as the production app.
resource apps 'Microsoft.Graph/applications@v1.0' = [
  for env in environments: {
    uniqueName: '${namePrefix}-web-${env.name}'
    displayName: 'IT support agent (${env.name}, ${namePrefix})'
    signInAudience: 'AzureADMyOrg'
    web: {
      redirectUris: [
        env.redirectUri
      ]
    }
    optionalClaims: {
      idToken: [
        {
          name: 'upn'
        }
      ]
    }
    requiredResourceAccess: [
      {
        resourceAppId: foundryApi.appId
        resourceAccess: [
          {
            id: filter(foundryApi.oauth2PermissionScopes, s => s.value == userImpersonation)[0].id
            type: 'Scope'
          }
        ]
      }
      {
        resourceAppId: storageApi.appId
        resourceAccess: [
          {
            id: filter(storageApi.oauth2PermissionScopes, s => s.value == userImpersonation)[0].id
            type: 'Scope'
          }
        ]
      }
      {
        resourceAppId: graphApi.appId
        resourceAccess: map(signInScopes, scope => {
          id: filter(graphApi.oauth2PermissionScopes, s => s.value == scope)[0].id
          type: 'Scope'
        })
      }
    ]
  }
]

// The web app's managed identity is the app's only credential: there is no client secret.
resource webTrust 'Microsoft.Graph/applications/federatedIdentityCredentials@v1.0' = [
  for (env, i) in environments: {
    name: '${namePrefix}-web-${env.name}/web-identity'
    issuer: '${az.environment().authentication.loginEndpoint}${tenant().tenantId}/v2.0'
    subject: env.webPrincipalId
    audiences: [
      'api://AzureADTokenExchange'
    ]
    dependsOn: [
      apps[i]
    ]
  }
]

resource servicePrincipals 'Microsoft.Graph/servicePrincipals@v1.0' = [
  for (env, i) in environments: {
    appId: apps[i].appId
    appRoleAssignmentRequired: true
    tags: [
      'WindowsAzureActiveDirectoryIntegratedApp'
    ]
  }
]

resource userAssignments 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [
  for (env, i) in environments: if (assignGroupsToApps) {
    appRoleId: '00000000-0000-0000-0000-000000000000'
    principalId: usersGroup.id
    resourceId: servicePrincipals[i].id
  }
]

resource itStaffAssignments 'Microsoft.Graph/appRoleAssignedTo@v1.0' = [
  for (env, i) in environments: if (assignGroupsToApps) {
    appRoleId: '00000000-0000-0000-0000-000000000000'
    principalId: itStaffGroup.id
    resourceId: servicePrincipals[i].id
  }
]

resource foundryConsent 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = [
  for (env, i) in environments: if (grantAdminConsent) {
    clientId: servicePrincipals[i].id
    consentType: 'AllPrincipals'
    resourceId: foundryApi.id
    scope: userImpersonation
  }
]

resource storageConsent 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = [
  for (env, i) in environments: if (grantAdminConsent) {
    clientId: servicePrincipals[i].id
    consentType: 'AllPrincipals'
    resourceId: storageApi.id
    scope: userImpersonation
  }
]

resource signInConsent 'Microsoft.Graph/oauth2PermissionGrants@v1.0' = [
  for (env, i) in environments: if (grantAdminConsent) {
    clientId: servicePrincipals[i].id
    consentType: 'AllPrincipals'
    resourceId: graphApi.id
    scope: join(signInScopes, ' ')
  }
]

output testClientId string = apps[0].appId
output prodClientId string = apps[1].appId
output usersGroupId string = usersGroup.id
output itStaffGroupId string = itStaffGroup.id
