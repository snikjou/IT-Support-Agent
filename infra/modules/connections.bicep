// Project connections that the agent's MCP tools use.
param accountName string
param projectName string
param knowledgeBaseEndpoint string

// A separate flag, because what-if omits a resource whose condition depends on a runtime value such as the URL.
param enableTickets bool

@description('URL of the ticket guard.')
param ticketGuardUrl string

@secure()
param mcpHttpToken string

resource account 'Microsoft.CognitiveServices/accounts@2026-11-01' existing = {
  name: accountName

  resource project 'projects' existing = {
    name: projectName
  }
}

resource knowledge 'Microsoft.CognitiveServices/accounts/projects/connections@2026-11-01' = {
  parent: account::project
  name: 'policies-knowledge'
  properties: {
    category: 'RemoteTool'
    // Documented for MCP connections, but missing from the published resource types.
    #disable-next-line BCP036
    authType: 'ProjectManagedIdentity'
    target: knowledgeBaseEndpoint
    audience: 'https://search.azure.com/'
    isSharedToAll: true
    metadata: {
      ApiType: 'Azure'
    }
  }
}

// The guard forwards this header to the Zammad MCP server, so the app never stores the token.
// It isn't a Zammad credential: only the MCP server holds the Zammad API token.
resource tickets 'Microsoft.CognitiveServices/accounts/projects/connections@2026-11-01' = if (enableTickets) {
  parent: account::project
  name: 'zammad-tickets'
  properties: {
    category: 'RemoteTool'
    authType: 'CustomKeys'
    target: ticketGuardUrl
    isSharedToAll: true
    credentials: {
      keys: {
        Authorization: 'Bearer ${mcpHttpToken}'
      }
    }
  }
  dependsOn: [knowledge]
}

output knowledgeConnectionName string = knowledge.name
output ticketConnectionName string = enableTickets ? tickets.name : ''
