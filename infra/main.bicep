// Run by the pipeline into one environment's resource group. The identities, registry, logs and Container Apps
// environment come from foundation.bicep, which bootstrap runs. Outputs never contain secrets.
targetScope = 'resourceGroup'

@allowed([
  'test'
  'prod'
])
param env string

@minLength(3)
@maxLength(16)
param prefix string

param location string = resourceGroup().location

@description('Object ID of the Entra group whose members use the app.')
param usersGroupId string

@description('Object ID of the Entra group that may also read IT staff documents.')
param itStaffGroupId string

@description('App registration of this environment, for sign-in. Empty deploys without the web chat.')
param entraClientId string = ''

@description('Resource ID of your existing storage account with the documents. Empty creates one with samples.')
param docsStorageAccountId string = ''

param allStaffContainer string = 'policies-and-operational-procedures'
param itStaffContainer string = 'it-staff-documents'

@description('Address of your Zammad site. Empty deploys without ticket tools.')
param zammadUrl string = ''

@secure()
@description('Zammad API token with only the admin.user permission.')
param zammadApiToken string = ''

@secure()
@description('Token of the hosted Zammad MCP server. Bootstrap generates it.')
param mcpHttpToken string = ''

@description('Web app image, pinned by digest. Empty deploys without the web app, for example in a local what-if.')
param webImage string = ''

@secure()
@description('Signs the assertions that tell the ticket guard who the user is. A new key per deployment is fine.')
param ticketAssertionKey string = '${newGuid()}${newGuid()}'

@description('Chat model capacity in thousands of tokens per minute.')
param chatCapacity int = 100

@description('Embedding model capacity in thousands of tokens per minute.')
param embeddingCapacity int = 30

var tags = resourceGroup().tags
var suffix = take(uniqueString(resourceGroup().id), 6)
var sharedGroup = resourceGroup('rg-${prefix}-shared')
var knowledgeBaseName = 'policies-and-operational-procedures'
var createDocumentStorage = empty(docsStorageAccountId)
var ticketing = !empty(zammadUrl) && !empty(zammadApiToken) && !empty(mcpHttpToken)
var zammadMcpName = 'ca-${prefix}-mcp-${env}'
var webAppName = 'ca-${prefix}-${env}'
var sampleDocsName = 'docs${take(replace(prefix, '-', ''), 10)}${env}${suffix}'
var docsAccountName = createDocumentStorage ? sampleDocsName : last(split(docsStorageAccountId, '/'))

resource webIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = {
  scope: sharedGroup
  name: 'id-${prefix}-web-${env}'
}

resource searchIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' existing = {
  scope: sharedGroup
  name: 'id-${prefix}-search-${env}'
}

resource containerEnvironment 'Microsoft.App/managedEnvironments@2026-01-01' existing = {
  name: 'cae-${prefix}-${env}'
}

module foundry 'modules/foundry.bicep' = {
  name: 'foundry'
  params: {
    name: 'aif-${prefix}-${env}-${suffix}'
    location: location
    tags: tags
    chatCapacity: chatCapacity
    embeddingCapacity: embeddingCapacity
    searchPrincipalId: searchIdentity.properties.principalId
  }
}

module search 'modules/search.bicep' = {
  name: 'search'
  params: {
    name: 'srch-${prefix}-${env}-${suffix}'
    location: location
    tags: tags
    identityId: searchIdentity.id
    projectPrincipalId: foundry.outputs.projectPrincipalId
  }
}

module appStorage 'modules/app-storage.bicep' = {
  name: 'app-storage'
  params: {
    name: 'st${take(replace(prefix, '-', ''), 12)}${env}${suffix}'
    perimeterName: 'nsp-${prefix}-${env}'
    location: location
    tags: tags
    webPrincipalId: webIdentity.properties.principalId
  }
}

module documents 'modules/documents.bicep' = if (createDocumentStorage) {
  name: 'documents'
  params: {
    name: sampleDocsName
    location: location
    tags: tags
    allStaffContainer: allStaffContainer
    itStaffContainer: itStaffContainer
    searchPrincipalId: searchIdentity.properties.principalId
    usersGroupId: usersGroupId
    itStaffGroupId: itStaffGroupId
  }
}

module monitoring 'modules/monitoring.bicep' = {
  name: 'monitoring'
  params: {
    name: 'appi-${prefix}-${env}'
    location: location
    tags: tags
    workspaceName: 'log-${prefix}-${env}'
    webPrincipalId: webIdentity.properties.principalId
  }
}

module connections 'modules/connections.bicep' = {
  name: 'connections'
  params: {
    accountName: foundry.outputs.accountName
    projectName: foundry.outputs.projectName
    knowledgeBaseEndpoint: '${search.outputs.endpoint}/knowledgebases/${knowledgeBaseName}/mcp?api-version=2026-11-01-preview'
    enableTickets: ticketing
    ticketGuardUrl: 'https://${webAppName}.${containerEnvironment.properties.defaultDomain}/mcp-guard'
    mcpHttpToken: mcpHttpToken
  }
}

module zammadMcp 'modules/zammad-mcp.bicep' = if (ticketing) {
  name: 'zammad-mcp'
  params: {
    name: zammadMcpName
    location: location
    tags: tags
    environmentId: containerEnvironment.id
    zammadUrl: zammadUrl
    zammadApiToken: zammadApiToken
    mcpHttpToken: mcpHttpToken
  }
}

module webApp 'modules/web-app.bicep' = if (!empty(webImage)) {
  name: 'web-app'
  params: {
    name: webAppName
    location: location
    tags: tags
    environmentId: containerEnvironment.id
    image: webImage
    identityId: webIdentity.id
    identityClientId: webIdentity.properties.clientId
    ticketUpstreamUrl: ticketing ? 'https://${zammadMcp!.outputs.fqdn}/mcp' : ''
    tableEndpoint: appStorage.outputs.tableEndpoint
    minReplicas: env == 'prod' ? 1 : 0
    mcpHttpToken: mcpHttpToken
    ticketAssertionKey: ticketAssertionKey
    publicUrl: 'https://${webAppName}.${containerEnvironment.properties.defaultDomain}'
    entraClientId: entraClientId
    projectEndpoint: foundry.outputs.projectEndpoint
    docsBlobUrl: 'https://${docsAccountName}.blob.${environment().suffixes.storage}'
    allStaffContainer: allStaffContainer
    itStaffContainer: itStaffContainer
    appInsightsConnectionString: monitoring.outputs.connectionString
  }
}

output projectEndpoint string = foundry.outputs.projectEndpoint
output projectId string = foundry.outputs.projectId
output agentGuardrailId string = foundry.outputs.agentGuardrailId
output webPrincipalId string = webIdentity.properties.principalId
output webAppUrl string = empty(webImage) ? '' : 'https://${webApp!.outputs.fqdn}'
output openAiEndpoint string = foundry.outputs.openAiEndpoint
output chatDeploymentName string = foundry.outputs.chatDeploymentName
output embeddingDeploymentName string = foundry.outputs.embeddingDeploymentName
output searchEndpoint string = search.outputs.endpoint
output searchIdentityId string = searchIdentity.id
output knowledgeBaseName string = knowledgeBaseName
output knowledgeConnectionName string = connections.outputs.knowledgeConnectionName
output ticketConnectionName string = connections.outputs.ticketConnectionName
output appStorageAccountId string = appStorage.outputs.id
output documentStorageAccountId string = createDocumentStorage ? documents!.outputs.id : docsStorageAccountId
output sampleStorageNetworkAccess string = createDocumentStorage ? documents!.outputs.publicNetworkAccess : ''
output appInsightsName string = monitoring.outputs.name
output zammadMcpName string = ticketing ? zammadMcpName : ''
output webAppName string = empty(webImage) ? '' : webAppName
