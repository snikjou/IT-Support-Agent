// Web app: the ticket guard that Agent Service calls (the chat comes later). External ingress, because Agent
// Service and users reach it from outside the environment.
param name string
param location string
param tags object
param environmentId string

@description('Container image in the shared registry, pinned by digest.')
param image string

param identityId string
param identityClientId string

@description('MCP endpoint of the Zammad MCP server. Empty deploys without ticket tools.')
param ticketUpstreamUrl string

param tableEndpoint string
param minReplicas int

@secure()
param mcpHttpToken string

@secure()
param ticketAssertionKey string

var port = 8000
var ticketing = !empty(ticketUpstreamUrl)

resource app 'Microsoft.App/containerApps@2026-01-01' = {
  name: name
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityId}': {}
    }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: port
        transport: 'auto'
        allowInsecure: false
      }
      registries: [
        {
          server: split(image, '/')[0]
          identity: identityId
        }
      ]
      secrets: ticketing
        ? [
            { name: 'mcp-http-token', value: mcpHttpToken }
            { name: 'ticket-assertion-key', value: ticketAssertionKey }
          ]
        : []
    }
    template: {
      containers: [
        {
          name: 'web'
          image: image
          env: concat(
            [
              { name: 'AZURE_CLIENT_ID', value: identityClientId }
              { name: 'TABLE_ENDPOINT', value: tableEndpoint }
            ],
            ticketing
              ? [
                  { name: 'TICKET_UPSTREAM_URL', value: ticketUpstreamUrl }
                  { name: 'MCP_HTTP_TOKEN', secretRef: 'mcp-http-token' }
                  { name: 'TICKET_ASSERTION_KEY', secretRef: 'ticket-assertion-key' }
                ]
              : []
          )
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          probes: [
            {
              type: 'Liveness'
              httpGet: {
                path: '/healthz'
                port: port
              }
              periodSeconds: 30
            }
            {
              type: 'Readiness'
              httpGet: {
                path: '/healthz'
                port: port
              }
              periodSeconds: 10
            }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        // One replica: later, the chat keeps sign-in sessions in memory.
        maxReplicas: 1
      }
    }
  }
}

output fqdn string = app.properties.configuration.ingress.fqdn
