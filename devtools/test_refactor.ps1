param([string]$Root = (Split-Path -Parent (Split-Path -Parent $PSScriptRoot)))
chcp 65001 | Out-Null
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Set-Location $Root
python (Join-Path $Root 'devtools\test_refactor.py')
$code = $LASTEXITCODE
Write-Host ""
if ($code -eq 0) { Write-Host "PASS" -ForegroundColor Green }
else { Write-Host "FAIL (exit $code)" -ForegroundColor Red }
return $code