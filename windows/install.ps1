$ErrorActionPreference = 'Stop'
$ComposeFile = Join-Path $PSScriptRoot '../docker/compose.yaml'

function Invoke-Compose {
    & docker compose -f $ComposeFile @args
    if ($LASTEXITCODE -ne 0) { throw "Docker Compose failed with exit code $LASTEXITCODE." }
}

if (-not $env:DARNAHI_LAN_IP) {
    $route = Get-NetRoute -AddressFamily IPv4 -DestinationPrefix '0.0.0.0/0' |
        Where-Object { $_.NextHop -ne '0.0.0.0' -and $_.InterfaceAlias -notmatch 'WSL|vEthernet|Loopback' } |
        Sort-Object RouteMetric, InterfaceMetric |
        Select-Object -First 1
    if ($route) {
        $address = Get-NetIPAddress -AddressFamily IPv4 -InterfaceIndex $route.InterfaceIndex |
            Where-Object { $_.IPAddress -notlike '169.254.*' -and $_.AddressState -eq 'Preferred' } |
            Select-Object -First 1
        if ($address) { $env:DARNAHI_LAN_IP = $address.IPAddress }
    }
}
if (-not $env:DARNAHI_LAN_IP) { throw 'Set $env:DARNAHI_LAN_IP to the Windows host IP and rerun this script.' }

Invoke-Compose build darnahi
Invoke-Compose run --rm --no-deps darnahi --init-only
Invoke-Compose up -d
Write-Host "Open http://localhost:3001 and sign in as ADMIN. The QR points to $($env:DARNAHI_LAN_IP):3001."
