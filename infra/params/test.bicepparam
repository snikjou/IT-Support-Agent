// Values come from the GitHub environment, so a fork never has to edit this file.
using '../main.bicep'

param env = 'test'
param prefix = readEnvironmentVariable('RESOURCE_PREFIX')
param usersGroupId = readEnvironmentVariable('USERS_GROUP_ID')
param itStaffGroupId = readEnvironmentVariable('IT_STAFF_GROUP_ID')
param docsStorageAccountId = readEnvironmentVariable('DOCS_STORAGE_ACCOUNT_ID', '')
param allStaffContainer = readEnvironmentVariable('DOCS_CONTAINER_ALL', 'policies-and-operational-procedures')
param itStaffContainer = readEnvironmentVariable('DOCS_CONTAINER_IT', 'it-staff-documents')
param zammadUrl = readEnvironmentVariable('ZAMMAD_URL', '')
param zammadApiToken = readEnvironmentVariable('ZAMMAD_API_TOKEN', '')
param mcpHttpToken = readEnvironmentVariable('MCP_HTTP_TOKEN', '')
param webImage = readEnvironmentVariable('WEB_IMAGE', '')
param entraClientId = readEnvironmentVariable('ENTRA_CLIENT_ID', '')
// The evaluation runs against test, so it needs room for the agent and the judge model.
param chatCapacity = int(readEnvironmentVariable('CHAT_CAPACITY', '100'))
