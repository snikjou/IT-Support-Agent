// Values come from the GitHub environment, so a fork never has to edit this file.
using '../main.bicep'

param env = 'prod'
param prefix = readEnvironmentVariable('RESOURCE_PREFIX')
param usersGroupId = readEnvironmentVariable('USERS_GROUP_ID')
param itStaffGroupId = readEnvironmentVariable('IT_STAFF_GROUP_ID')
param docsStorageAccountId = readEnvironmentVariable('DOCS_STORAGE_ACCOUNT_ID', '')
param allStaffContainer = readEnvironmentVariable('DOCS_CONTAINER_ALL', 'policies-and-operational-procedures')
param itStaffContainer = readEnvironmentVariable('DOCS_CONTAINER_IT', 'it-staff-documents')
param zammadMcpUrl = readEnvironmentVariable('ZAMMAD_MCP_URL', '')
param zammadMcpToken = readEnvironmentVariable('ZAMMAD_MCP_TOKEN', '')
param chatCapacity = 100
