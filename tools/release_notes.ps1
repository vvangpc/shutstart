[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $Tag,
    [Parameter(Mandatory)][string] $Destination
)

$ErrorActionPreference = 'Stop'
$lines = Get-Content -LiteralPath (Join-Path $PSScriptRoot '../CHANGELOG.md') -Encoding utf8
$version = $Tag -replace '^v', ''
$heading = '^## \[' + [Regex]::Escape($version) + '\]'
$body = [Collections.Generic.List[string]]::new()
$active = $false
foreach ($line in $lines) {
    if ($active) {
        if ($line -match '^## \[|^\[[^\]]+\]: ') { break }
        $body.Add($line)
    } elseif ($line -match $heading) {
        $active = $true
    }
}
if (!$active) { Write-Output "::warning::CHANGELOG.md has no section for $Tag" }
$content = ($body -join [Environment]::NewLine).Trim() + [Environment]::NewLine
[IO.File]::WriteAllText($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination), $content, [Text.UTF8Encoding]::new($false))
