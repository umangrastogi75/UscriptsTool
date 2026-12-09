. "$PSScriptRoot\VCenterConnection.ps1"

function Write-UpgradeProgress($Address, $Message) {
    foreach ($line in ($Message -split '\r?\n')) {
        if ($line.Trim()) { [Console]::Error.WriteLine("ESXI_PROGRESS: ${Address}: $line") }
    }
}

function Connect-ESXi($Address, $Credential) {
    Connect-VIServer -Server $Address -Credential $Credential -NotDefault 3>&1 | Write-OutputWithWarnings
}

function Disconnect-ESXi($Connection) {
    if ($Connection) {
        Disconnect-VIServer -Server $Connection -Confirm:$false -ErrorAction Continue 3>&1 |
            Write-OutputWithWarnings | Out-Null
    }
}

function Get-ESXiHost($Connection) {
    $service = Get-View -Id ServiceInstance -Server $Connection 3>&1 | Write-OutputWithWarnings
    if ($service.Content.About.ApiType -ne 'HostAgent') { throw 'Expected a direct ESXi endpoint, not vCenter.' }
    $inventory = @(Get-VMHost -Server $Connection 3>&1 | Write-OutputWithWarnings)
    if ($inventory.Count -ne 1) { throw 'Expected exactly one ESXi host.' }
    $view = Get-View -Id $inventory[0].ExtensionData.MoRef -Server $Connection `
        -Property Runtime.ConnectionState, Runtime.BootTime, Summary.Hardware.Uuid, Config.Product 3>&1 |
        Write-OutputWithWarnings
    if ($view.Runtime.ConnectionState -ne 'connected' -or -not $view.Runtime.BootTime -or
        -not $view.Summary.Hardware.Uuid -or -not $view.Config.Product.Version -or -not $view.Config.Product.Build) {
        throw 'ESXi did not report a connected host with identity, boot time, version, and build.'
    }
    [PSCustomObject]@{ HostObject = $inventory[0]; View = $view }
}

function Wait-ESXiReboot($Address, $Credential, $Uuid, $PreviousBoot) {
    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    do {
        $connection = $null
        try {
            $connection = Connect-ESXi $Address $Credential
            $current = (Get-ESXiHost $connection).View
        }
        catch {
            $current = $null
            $lastSeen = $_.Exception.Message
        }
        finally {
            Disconnect-ESXi $connection
        }
        if ($current) {
            if ($current.Summary.Hardware.Uuid -ne $Uuid) { throw 'A different ESXi host answered at this IP address.' }
            if ($current.Runtime.BootTime -gt $PreviousBoot) { return $current }
            $lastSeen = 'Host answered but still reports the previous boot time.'
        }
        Write-UpgradeProgress $Address 'Reboot verification Pending'
        Start-Sleep -Seconds 15
    } while ($timer.Elapsed.TotalMinutes -lt 30)
    throw "ESXi did not return with a newer boot time within the reboot wait window. Last check: $lastSeen"
}

$rows = [System.Collections.Generic.List[object]]::new()
$password = $null
try {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    if ($request.username -isnot [string] -or [string]::IsNullOrWhiteSpace($request.username) -or
        $request.password -isnot [string] -or -not $request.password) {
        throw 'Enter an ESXi username and password.'
    }
    $password = $request.password
    if ($request.confirmed -isnot [bool] -or -not $request.confirmed) {
        throw 'Confirm the updates and potential forced reboots before running.'
    }
    if ($request.depotPath -isnot [string] -or
        $request.depotPath -notmatch '\A/vmfs/volumes/[^/\r\n]+/(?:[^/\r\n]+/)*[^/\r\n]+\.zip\z' -or
        $request.depotPath -match '/\.\.?/') {
        throw 'Enter an absolute ESXi datastore ZIP path under /vmfs/volumes/.'
    }
    if ($request.profile -isnot [string] -or [string]::IsNullOrWhiteSpace($request.profile) -or
        $request.profile -match '[\r\n]') {
        throw 'Enter the exact image profile name.'
    }
    Assert-ESXiAddresses $request.hosts

    Import-Module VMware.VimAutomation.Core 3>&1 | Write-OutputWithWarnings | Out-Null
    $secure = ConvertTo-SecureString $password -AsPlainText -Force
    $credential = [System.Management.Automation.PSCredential]::new($request.username, $secure)
    $request.password = $null

    foreach ($address in $request.hosts) {
        $connection = $null
        $stage = 'connecting directly to ESXi'
        try {
            Write-UpgradeProgress $address 'Connecting directly to ESXi.'
            $connection = Connect-ESXi $address $credential
            $hostInfo = Get-ESXiHost $connection
            $before = $hostInfo.View
            $stage = 'applying the ESXCLI image profile'
            $cli = Get-EsxCli -VMHost $hostInfo.HostObject -Server $connection -V2 3>&1 | Write-OutputWithWarnings
            Write-UpgradeProgress $address "Applying profile '$($request.profile)' from '$($request.depotPath)'."
            $update = $cli.software.profile.update.Invoke(@{
                depot = @($request.depotPath)
                profile = $request.profile
                nohardwarewarning = $true
            })
            if ($update.Message) { Write-UpgradeProgress $address ($update.Message -join "`n") }
            $reboot = $false
            if (-not [bool]::TryParse([string]$update.RebootRequired, [ref]$reboot)) {
                throw 'ESXCLI did not report whether a reboot is required. Check the host before retrying.'
            }
            if ($reboot) {
                $stage = 'requesting a reboot'
                Write-UpgradeProgress $address 'ESXCLI requires a reboot. Requesting the approved forced reboot.'
                if (-not $before.RebootHost_Task($true)) { throw 'ESXi did not return a reboot task.' }
                Disconnect-ESXi $connection
                $connection = $null
                $stage = 'waiting for ESXi to return after reboot'
                Write-UpgradeProgress $address 'Waiting for the same host to reconnect with a newer boot time.'
                $after = Wait-ESXiReboot $address $credential $before.Summary.Hardware.Uuid $before.Runtime.BootTime
            } else {
                $stage = 'checking that ESXi is online'
                Write-UpgradeProgress $address 'No reboot required. Checking that ESXi is online.'
                $after = (Get-ESXiHost $connection).View
                if ($after.Summary.Hardware.Uuid -ne $before.Summary.Hardware.Uuid) {
                    throw 'ESXi host identity changed during the update.'
                }
            }
            $rows.Add([PSCustomObject]@{
                Host = $address
                Version = $after.Config.Product.Version
                Build = $after.Config.Product.Build
                Rebooted = $reboot
            })
            Write-UpgradeProgress $address "Complete. Running ESXi $($after.Config.Product.Version) build $($after.Config.Product.Build)."
        }
        catch {
            Write-UpgradeProgress $address "Failed while $stage. Stopping the batch."
            throw "${address}: failed while $stage. $($_.Exception.Message) Batch stopped; later hosts were not processed."
        }
        finally {
            Disconnect-ESXi $connection
        }
    }
    [Console]::Out.Write((ConvertTo-Json -InputObject ($rows.ToArray()) -Compress))
}
catch {
    $message = $_.Exception.Message
    if ($password) { $message = $message.Replace($password, '[redacted]') }
    [Console]::Error.WriteLine($message)
    [Console]::Out.Write((ConvertTo-Json -InputObject ($rows.ToArray()) -Compress))
    exit 1
}
