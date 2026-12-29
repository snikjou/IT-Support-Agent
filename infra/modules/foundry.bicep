param name string
param location string
param tags object
param chatCapacity int
param embeddingCapacity int
param searchPrincipalId string

var cognitiveServicesUser = 'a97b65f3-24c7-4388-baec-2e87135dc908'
var openAiUser = '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
var chatModel = { name: 'gpt-5.4-mini', version: '2026-03-17' }
var embeddingModel = { name: 'text-embedding-3-large', version: '1' }

// Block harmful content in prompts and answers, and prompt injection from users and documents.
var harmFilters = [
  for filter in ['Hate', 'Sexual', 'Violence', 'Selfharm']: {
    name: filter
    blocking: true
    enabled: true
    severityThreshold: 'Medium'
    source: 'Prompt'
  }
]
var completionHarmFilters = [
  for filter in ['Hate', 'Sexual', 'Violence', 'Selfharm']: {
    name: filter
    blocking: true
    enabled: true
    severityThreshold: 'Medium'
    source: 'Completion'
  }
]
var shieldFilters = [
  { name: 'Jailbreak', blocking: true, enabled: true, source: 'Prompt' }
  { name: 'Indirect Attack', blocking: true, enabled: true, source: 'Prompt' }
  { name: 'Protected Material Text', blocking: true, enabled: true, source: 'Completion' }
  { name: 'Protected Material Code', blocking: true, enabled: true, source: 'Completion' }
]

resource account 'Microsoft.CognitiveServices/accounts@2026-11-01' = {
  name: name
  location: location
  tags: tags
  kind: 'AIServices'
  sku: {
    name: 'S0'
  }
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    allowProjectManagement: true
    customSubDomainName: name
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2026-11-01' = {
  parent: account
  name: 'support'
  location: location
  tags: tags
  identity: {
    type: 'SystemAssigned'
  }
  properties: {
    displayName: 'IT support agent'
    description: 'Agent, knowledge and ticket tool connections.'
  }
}

// The service rejects parallel changes to one account, so its child resources are created one at a time.
resource contentFilter 'Microsoft.CognitiveServices/accounts/raiPolicies@2026-11-01' = {
  parent: account
  name: 'it-support'
  properties: {
    basePolicyName: 'Microsoft.DefaultV2'
    mode: 'Blocking'
    contentFilters: concat(harmFilters, completionHarmFilters, shieldFilters)
  }
  dependsOn: [project]
}

// The agent's guardrail replaces the model's, so it repeats those filters and adds a check for injected
// instructions in tool results (preview). Learn doesn't list MCP tools as supported for that check.
resource agentGuardrail 'Microsoft.CognitiveServices/accounts/raiPolicies@2026-11-01' = {
  parent: account
  name: 'it-support-agent'
  properties: {
    basePolicyName: 'Microsoft.DefaultV2'
    mode: 'Blocking'
    contentFilters: concat(harmFilters, completionHarmFilters, shieldFilters, [
      { name: 'Indirect Attack', blocking: true, enabled: true, source: 'PostToolCall' }
    ])
  }
  dependsOn: [contentFilter]
}

resource chat 'Microsoft.CognitiveServices/accounts/deployments@2026-11-01' = {
  parent: account
  name: chatModel.name
  sku: {
    name: 'GlobalStandard'
    capacity: chatCapacity
  }
  properties: {
    model: union(chatModel, { format: 'OpenAI' })
    raiPolicyName: contentFilter.name
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  dependsOn: [agentGuardrail]
}

resource embedding 'Microsoft.CognitiveServices/accounts/deployments@2026-11-01' = {
  parent: account
  name: embeddingModel.name
  sku: {
    name: 'GlobalStandard'
    capacity: embeddingCapacity
  }
  properties: {
    model: union(embeddingModel, { format: 'OpenAI' })
    versionUpgradeOption: 'NoAutoUpgrade'
  }
  dependsOn: [chat]
}

// The knowledge base calls the chat and embedding models as the search service.
resource searchModelAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [
  for role in [cognitiveServicesUser, openAiUser]: {
    scope: account
    name: guid(account.id, searchPrincipalId, role)
    properties: {
      roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', role)
      principalId: searchPrincipalId
      principalType: 'ServicePrincipal'
    }
  }
]

output accountName string = account.name
output projectName string = project.name
output projectId string = project.id
output agentGuardrailId string = agentGuardrail.id
output projectPrincipalId string = project.identity.principalId
output projectEndpoint string = 'https://${name}.services.ai.azure.com/api/projects/${project.name}'
output openAiEndpoint string = 'https://${name}.openai.azure.com'
output chatDeploymentName string = chat.name
output embeddingDeploymentName string = embedding.name
