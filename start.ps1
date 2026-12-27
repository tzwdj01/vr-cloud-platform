param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8800
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
Write-Host "Starting Private VR Cloud Platform at http://$BindHost`:$Port" -ForegroundColor Cyan
python server.py --host $BindHost --port $Port
