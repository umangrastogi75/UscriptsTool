$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

function Write-OutputWithWarnings {
    process {
        if ($_ -is [System.Management.Automation.WarningRecord]) {
            [Console]::Error.WriteLine($_.Message)
        } else {
            $_
        }
    }
}

function Read-VCenterRequest {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    if (-not $request.server -or -not $request.username -or -not $request.password) {
        throw 'Server, username, and password are required.'
    }
    $request
}

function Assert-ESXiAddresses {
    param($Hosts)

    if ($Hosts -isnot [array] -or -not $Hosts.Count) { throw 'Enter at least one ESXi IPv4 address.' }
    $addresses = [System.Collections.Generic.HashSet[string]]::new()
    foreach ($address in $Hosts) {
        $parsed = $null
        if ($address -isnot [string] -or $address -notmatch '\A(?:[0-9]{1,3}\.){3}[0-9]{1,3}\z' -or
            -not [System.Net.IPAddress]::TryParse($address, [ref]$parsed) -or
            $parsed.ToString() -cne $address -or -not $addresses.Add($address)) {
            throw 'Enter distinct ESXi IPv4 addresses in standard dotted-decimal notation.'
        }
    }
}

function Invoke-VCenterOperation {
    param($Request, [scriptblock]$Action)

    $connection = $null
    try {
        Import-Module VMware.VimAutomation.Core -ErrorAction Stop 3>&1 | Write-OutputWithWarnings
        $securePassword = ConvertTo-SecureString $Request.password -AsPlainText -Force
        $credential = [System.Management.Automation.PSCredential]::new($Request.username, $securePassword)
        $Request.password = $null

        $connection = Connect-VIServer -Server $Request.server -Credential $credential -NotDefault -ErrorAction Stop 3>&1 | Write-OutputWithWarnings
        & $Action $connection
    }
    finally {
        if ($connection) {
            Disconnect-VIServer -Server $connection -Confirm:$false -ErrorAction Continue 3>&1 | Write-OutputWithWarnings | Out-Null
        }
    }
}

function Get-VCenterLicenseManagers {
    param($Connection, $ServiceInstance)

    $licenseMgr = Get-View -Id $ServiceInstance.Content.LicenseManager -Server $Connection 3>&1 | Write-OutputWithWarnings
    if (-not $licenseMgr.LicenseAssignmentManager) {
        throw 'The server did not return a vCenter License Assignment Manager.'
    }
    $assignmentMgr = Get-View -Id $licenseMgr.LicenseAssignmentManager -Server $Connection 3>&1 | Write-OutputWithWarnings
    [PSCustomObject]@{ Inventory = $licenseMgr; Assignments = $assignmentMgr }
}

function Invoke-VCenterLicenseOperation {
    param($Request, [scriptblock]$Operation)

    Invoke-VCenterOperation -Request $Request -Action {
        param($connection)

        $serviceInstance = Get-View -Id ServiceInstance -Server $connection 3>&1 | Write-OutputWithWarnings
        $instanceUuid = $serviceInstance.Content.About.InstanceUuid
        if (-not $instanceUuid) {
            throw 'The server did not return a vCenter instance UUID.'
        }
        $managers = Get-VCenterLicenseManagers $connection $serviceInstance
        & $Operation $managers.Assignments $instanceUuid $managers.Inventory
    }
}
