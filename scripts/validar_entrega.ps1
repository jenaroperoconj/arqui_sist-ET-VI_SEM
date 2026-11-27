[CmdletBinding()]
param([switch]$SoloIntegracion)

$ErrorActionPreference = 'Stop'
$scriptPath = Join-Path $PSScriptRoot 'validar_entrega.py'
$options = @()
if ($SoloIntegracion) { $options += '--solo-integracion' }
& python $scriptPath @options
exit $LASTEXITCODE
