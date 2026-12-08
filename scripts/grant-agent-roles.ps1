<#
.SYNOPSIS
  Grant the hosted agent's Entra identity the data-plane roles it needs. Idempotent.

.DESCRIPTION
  `azd deploy` creates the agent's identity but grants it no data roles. Run this after the
  first deploy, and again if the agent is ever deleted and recreated (that makes a new identity;
  new versions of the same agent keep theirs).

  Each grant uses the narrowest scope that works. The table is the "hosted agent identity"
  rows of the role map in docs/kb-setup-handoff.md; keep the two in step.

  Agent identities don't resolve through Graph lookups (the portal's member picker can't find
  them either), so this matches on principalId and creates with --assignee-object-id.

.EXAMPLE
  ./scripts/grant-agent-roles.ps1 -WhatIf   # show what's missing, change nothing
  ./scripts/grant-agent-roles.ps1           # grant what's missing
#>
param(
    [string]$AgentName = "agent-framework-workflows-responses",
    [string]$ResourceGroup = "Agent-A-Thon",
    [string]$FoundryAccount = "aif-agent-a-thon",
    [string]$FoundryProject = "proj-agent-a-thon",
    [string]$SearchService = "proj-agent-a-thon-srch-lxxm",
    [string]$StorageAccount = "stagentathonkb",
    [string]$ContractsContainer = "partner-contracts",
    [switch]$WhatIf
)
$ErrorActionPreference = "Stop"

$raw = azd ai agent show $AgentName --output json | Out-String
$agent = $raw.Substring($raw.IndexOf("{")) | ConvertFrom-Json
$principal = $agent.instance_identity.principal_id
if (-not $principal) { throw "No instance_identity.principal_id for agent '$AgentName'. Is it deployed?" }

$sub = az account show --query id -o tsv
$rg = "/subscriptions/$sub/resourceGroups/$ResourceGroup/providers"
$account = "$rg/Microsoft.CognitiveServices/accounts/$FoundryAccount"

$grants = @(
    @{ Role = "Foundry User"; Scope = "$account/projects/$FoundryProject"; Why = "model calls (project)" },
    @{ Role = "Foundry User"; Scope = $account; Why = "model calls on the account route (gpt-6.2-sol workaround)" },
    @{ Role = "Search Index Data Reader"; Scope = "$rg/Microsoft.Search/searchServices/$SearchService"; Why = "knowledge base retrieval" },
    @{ Role = "Storage Blob Data Reader"; Scope = "$rg/Microsoft.Storage/storageAccounts/$StorageAccount/blobServices/default/containers/$ContractsContainer"; Why = "read partner contracts" }
)

Write-Host "Agent '$AgentName' identity: $principal"
foreach ($g in $grants) {
    $shown = $g.Scope.Replace($sub, "<sub>")   # keep the subscription ID out of logs and screenshots
    $count = az role assignment list --scope $g.Scope --role $g.Role --query "[?principalId=='$principal'] | length(@)" -o tsv
    if ([int]$count -gt 0) {
        Write-Host "  ok       $($g.Role) on $shown"
    }
    elseif ($WhatIf) {
        Write-Host "  MISSING  $($g.Role) on $shown  ($($g.Why))"
    }
    else {
        az role assignment create --assignee-object-id $principal --assignee-principal-type ServicePrincipal `
            --role $g.Role --scope $g.Scope --output none
        Write-Host "  granted  $($g.Role) on $shown  ($($g.Why))"
    }
}
