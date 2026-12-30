param name string
param location string
param tags object
param workspaceName string
param webPrincipalId string

var metricsPublisher = '3913510d-42f4-4e42-8a64-420c390055eb'

// Application Insights tables keep data for 90 days unless each one is set.
var tables = [
  'AppAvailabilityResults'
  'AppBrowserTimings'
  'AppDependencies'
  'AppEvents'
  'AppExceptions'
  'AppGenAIContent'
  'AppMetrics'
  'AppPageViews'
  'AppPerformanceCounters'
  'AppRequests'
  'AppSystemEvents'
  'AppTraces'
]

resource workspace 'Microsoft.OperationalInsights/workspaces@2025-07-01' existing = {
  name: workspaceName
}

resource retention 'Microsoft.OperationalInsights/workspaces/tables@2025-07-01' = [
  for table in tables: {
    parent: workspace
    name: table
    properties: {
      retentionInDays: workspace.properties.retentionInDays
      totalRetentionInDays: workspace.properties.retentionInDays
    }
  }
]

resource insights 'Microsoft.Insights/components@2020-02-02' = {
  name: name
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: workspace.id
    IngestionMode: 'LogAnalytics'
    DisableLocalAuth: true
  }
  dependsOn: [retention]
}

resource webPublish 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: insights
  name: guid(insights.id, webPrincipalId, metricsPublisher)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', metricsPublisher)
    principalId: webPrincipalId
    principalType: 'ServicePrincipal'
  }
}

output name string = insights.name
// Not a secret: local authentication is disabled, so the key in it can't send anything on its own.
output connectionString string = insights.properties.ConnectionString
