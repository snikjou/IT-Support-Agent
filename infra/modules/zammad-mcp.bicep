// Zammad MCP server (https://github.com/borgels/mcp-server-zammad, license FSL-1.1-ALv2). Ingress is internal
// only: its one caller is the ticket guard, which sets X-MCP-User from the signed-in user's validated token.
param name string
param location string
param tags object
param environmentId string
param zammadUrl string

@secure()
param zammadApiToken string

@secure()
param mcpHttpToken string

// Release v0.8.0, pinned by digest so that a moved tag can't change what runs.
var image = 'ghcr.io/borgels/mcp-server-zammad:v0.8.0@sha256:391df5b10a3421b75fbef124ba16d9786a1d6b050d2d715695e4dc5e73bf3bd8'
var port = 3000

resource app 'Microsoft.App/containerApps@2026-01-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: false
        targetPort: port
        transport: 'http'
        allowInsecure: false
      }
      secrets: [
        {
          name: 'zammad-api-token'
          value: zammadApiToken
        }
        {
          name: 'mcp-http-token'
          value: mcpHttpToken
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'mcp'
          image: image
          env: [
            { name: 'ZAMMAD_BASE_URL', value: zammadUrl }
            { name: 'ZAMMAD_API_TOKEN', secretRef: 'zammad-api-token' }
            { name: 'MCP_HTTP_TOKEN', secretRef: 'mcp-http-token' }
            { name: 'MCP_HTTP_HOST', value: '0.0.0.0' }
            { name: 'PORT', value: string(port) }
            { name: 'ZAMMAD_PROFILE', value: 'user' }
            // Every call acts as the user named in X-MCP-User, or fails. Never set ZAMMAD_ALLOW_TOKEN_USER: it
            // lets a call without a user run with the token owner's access.
            { name: 'ZAMMAD_TRUST_FORWARDED_USER', value: 'true' }
          ]
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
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
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

output fqdn string = app.properties.configuration.ingress.fqdn
