$ErrorActionPreference='Stop'
$base=Join-Path $PSScriptRoot '../work/ai-data'
$before=Get-Content (Join-Path $base 'pre-reboot.json') -Raw | ConvertFrom-Json
$event=Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Microsoft-Windows-Kernel-General';Id=12} -MaxEvents 1 -ErrorAction Stop
$boot=$event.TimeCreated.ToUniversalTime()
if ($event.RecordId -eq $before.bootRecord -or $boot -le [DateTimeOffset]::Parse($before.bootUtc).UtcDateTime){throw 'Awaiting a new OS boot'}
$state=Get-Content (Join-Path $base 'subscription-status.json') -Raw | ConvertFrom-Json
if ((Get-ScheduledTask -TaskName Codex-AIData-Subscription).State -ne 'Running' -or
    !$state.checked -or [DateTimeOffset]::Parse($state.checked).UtcDateTime -lt $boot -or
    $null -eq $state.errors -or @($state.errors.psobject.Properties).Count -ne 0 -or
    'joss-03021' -notin $state.eligible -or 'plos-1003285' -notin $state.eligible){
    throw 'Awaiting healthy post-boot subscription and both sources'
}
[pscustomobject]@{bootUtc=$boot;checked=$state.checked;version=$state.version;eligible=$state.eligible}