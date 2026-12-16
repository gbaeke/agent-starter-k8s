// Azure resources for the weather agent: a Foundry account and project with the model deployment,
// and Application Insights (on a Log Analytics workspace) connected to the project for traces and
// evaluation. Deployed into one resource group by `make azure-up`; `make azure-down` deletes it.

@description('Short prefix for resource names.')
param prefix string = 'weather'

param location string = resourceGroup().location

@description('Object id of the person (or group) that works with the project: gets Foundry User.')
param userObjectId string

@description('Model and version to deploy; the deployment gets the model name.')
param modelName string = 'gpt-6-luna'
param modelVersion string = '2026-09-22'

@description('Capacity in thousands of tokens per minute (GlobalStandard).')
param modelCapacity int = 50

var suffix = uniqueString(resourceGroup().id)
var foundryUserRole = '53ca6127-db72-4b80-b1b0-d745d6d5456d' // Foundry User (was Azure AI User)

resource logs 'Microsoft.OperationalInsights/workspaces@2025-07-01' = {
  name: 'log-${prefix}-${suffix}'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-${prefix}-${suffix}'
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logs.id
  }
}

resource foundry 'Microsoft.CognitiveServices/accounts@2026-09-01' = {
  name: 'fdy-${prefix}-${suffix}'
  location: location
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: 'fdy-${prefix}-${suffix}'
    allowProjectManagement: true
    publicNetworkAccess: 'Enabled'
    // kind has no Azure identity, so the agent uses an API key for now; on AKS this becomes
    // workload identity and local auth can be turned off.
    disableLocalAuth: false
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2026-09-01' = {
  parent: foundry
  name: 'proj-${prefix}'
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: 'Weather agent'
    description: 'Deep Agents weather agent on Kubernetes, registered as an external agent.'
  }
}

resource model 'Microsoft.CognitiveServices/accounts/deployments@2026-09-01' = {
  parent: foundry
  name: modelName
  // The account takes one change at a time: wait for the project and its connection.
  dependsOn: [appInsightsConnection]
  sku: { name: 'GlobalStandard', capacity: modelCapacity }
  properties: {
    model: { format: 'OpenAI', name: modelName, version: modelVersion }
    versionUpgradeOption: 'NoAutoUpgrade'
  }
}

// What the portal shows under Project details > Connected resources > AppInsights.
resource appInsightsConnection 'Microsoft.CognitiveServices/accounts/projects/connections@2026-09-01' = {
  parent: project
  name: appInsights.name
  properties: {
    category: 'AppInsights'
    target: appInsights.id
    authType: 'ApiKey'
    isSharedToAll: true
    credentials: { key: appInsights.properties.ConnectionString }
    metadata: { ApiType: 'Azure', ResourceId: appInsights.id }
  }
}

resource userOnFoundry 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: foundry
  name: guid(foundry.id, userObjectId, foundryUserRole)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', foundryUserRole)
    principalId: userObjectId
  }
}

output foundryName string = foundry.name
output projectEndpoint string = 'https://${foundry.properties.customSubDomainName}.services.ai.azure.com/api/projects/${project.name}'
output modelBaseUrl string = 'https://${foundry.properties.customSubDomainName}.openai.azure.com/openai/v1/'
output modelDeployment string = model.name
output appInsightsName string = appInsights.name
