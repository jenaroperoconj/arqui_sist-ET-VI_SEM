[CmdletBinding()]
param([switch]$SoloIntegracion)

$ErrorActionPreference = 'Stop'
function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "Fallo $Program (codigo $LASTEXITCODE). Revisa la salida anterior." }
}

Push-Location (Split-Path -Parent $PSScriptRoot)
$originalRate = $env:SHOPFAST_RATE_LIMIT
$originalDemo = $env:SHOPFAST_DEMO_ENABLED
$started = $false
try {
    $python = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    Write-Host 'Comprobando acceso al motor Docker y a Docker Compose...'
    Invoke-Checked $python @('-c', "from performance.locust_local import local_engine; import sys; sys.exit(0 if local_engine() else 'Selecciona un contexto Docker local para esta entrega.')")
    Invoke-Checked docker @('version', '--format', '{{.Server.Version}}')
    Invoke-Checked docker @('compose', 'version')
    Invoke-Checked $python @('deploy/init_env.py')

    $env:SHOPFAST_DEMO_ENABLED = '1'
    if (-not $SoloIntegracion) { $env:SHOPFAST_RATE_LIMIT = '2400' }
    Invoke-Checked docker @('compose', 'config', '--quiet')
    Write-Host 'Construyendo la pila y esperando a que sus servicios esten listos...'
    Invoke-Checked docker @('compose', 'up', '--build', '-d', '--wait', '--wait-timeout', '300')
    $started = $true
    Invoke-Checked docker @('compose', 'cp', 'web:/trust/ca.pem', 'shopfast-local-ca.pem')

    Write-Host 'Verificando HTTPS, modelo, autenticacion y entrega de un evento unico a MySQL...'
    Invoke-Checked $python @('scripts/verificar_local.py', '--api', 'https://localhost:8443', '--ca', 'shopfast-local-ca.pem', '--compose', '--output', 'evidence/verificacion_http_compose.json')
    $state = Invoke-Checked docker @('compose', 'ps', '--all', '--format', 'table {{.Service}}\t{{.State}}\t{{.Health}}')
    $safeLog = 'request_id=[a-f0-9]{32} method=(GET|POST) path=(/ready|/openapi\.json|/api/session|/track-interaction|/recommendations/(u001|new-user)) status=[0-9]{3} duration_us=[0-9]+'
    $logs = Invoke-Checked docker @('compose', 'logs', '--no-color', '--no-log-prefix', '--tail', '60', 'api')
    $entries = foreach ($line in $logs) { if ($line -match $safeLog) { $Matches[0] } }
    @([DateTime]::UtcNow.ToString('o'), $state, '', $entries) | Out-File -FilePath 'evidence/estado_compose.txt' -Encoding utf8
    Write-Host 'Integracion verificada. Resultados en evidence/verificacion_http_compose.json y evidence/estado_compose.txt.'

    if (-not $SoloIntegracion) {
        $loadPython = Join-Path $PWD '.venv/Scripts/python.exe'
        if (-not (Test-Path -LiteralPath $loadPython)) { Invoke-Checked $python @('-m', 'venv', '.venv') }
        Invoke-Checked $loadPython @('-m', 'pip', 'install', '--disable-pip-version-check', '--timeout', '20', '--retries', '2', 'locust==2.31.8')
        Write-Host 'Ejecutando la prueba Locust de diez minutos sobre la pila local...'
        Invoke-Checked $loadPython @('performance/locust_local.py', '--compose', '--output-dir', 'evidence/locust-compose')
        Write-Host 'Prueba de carga completada. Resultados en evidence/locust-compose.'
    }
} finally {
    $env:SHOPFAST_RATE_LIMIT = $originalRate
    $env:SHOPFAST_DEMO_ENABLED = $originalDemo
    try {
        if ($started) {
            Write-Host 'Aplicando la configuracion habitual de la API y mostrando el estado final...'
            Invoke-Checked docker @('compose', 'up', '-d', '--no-deps', '--wait', '--wait-timeout', '120', 'api')
            Invoke-Checked docker @('compose', 'ps', '--all', '--format', 'table {{.Service}}\t{{.State}}\t{{.Health}}')
        }
    } finally { Pop-Location }
}
