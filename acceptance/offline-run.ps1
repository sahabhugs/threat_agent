param([Parameter(Mandatory=$true)][string]$ReportDir)
$ErrorActionPreference = 'Stop'
if (Test-Path -LiteralPath $ReportDir) { throw 'Choose a new report directory.' }
$manifest = Get-Content -LiteralPath "$PSScriptRoot/manifest.json" -Raw -Encoding UTF8 | ConvertFrom-Json
if ($manifest.version -ne 1) { throw 'Unknown manifest version.' }
foreach ($entry in $manifest.files.PSObject.Properties) {
    if ([IO.Path]::IsPathRooted($entry.Name) -or ($entry.Name -split '[/\\]') -contains '..') {
        throw 'Invalid path in manifest.'
    }
    $actual = (Get-FileHash -LiteralPath (Join-Path $PSScriptRoot $entry.Name) -Algorithm SHA256).Hash
    if ($actual -ne $entry.Value) { throw "SHA-256 mismatch: $($entry.Name)" }
}
& docker image load -i "$PSScriptRoot/images.tar"
if ($LASTEXITCODE) { throw 'Offline image import failed.' }
foreach ($id in @($manifest.images.agent, $manifest.images.broker)) {
    if ($id -notmatch '^sha256:[a-f0-9]{64}$') { throw 'Invalid image ID.' }
    $identity = & docker image inspect --format '{{.Id}}' $id
    if ($LASTEXITCODE -or ($identity -ne $id)) { throw "Image missing: $id" }
}
& "$PSScriptRoot/agent-service/acceptance/replay.ps1" -ReportDir $ReportDir -Model "$PSScriptRoot/model.gguf" -AgentImage $manifest.images.agent -BrokerImage $manifest.images.broker
