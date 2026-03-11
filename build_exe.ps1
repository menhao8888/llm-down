param(
  [string]$Name = "llm-probe",
  [switch]$OneFile = $true,
  [switch]$NoConsole = $false
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

python -m pip install -U pip
python -m pip install -U pyinstaller

$one = ""
if ($OneFile) { $one = "--onefile" }

$noc = ""
if ($NoConsole) { $noc = "--noconsole" }

pyinstaller $one $noc --name $Name `
  --add-data "llm_probe_webui;llm_probe_webui" `
  .\llm_probe_web.py

Write-Host ""
Write-Host "Build done:"
Write-Host "  dist\$Name.exe"
