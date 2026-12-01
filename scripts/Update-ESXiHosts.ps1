. "$PSScriptRoot\VCenterConnection.ps1"

function Get-UpgradeHostView {
    param($Id, $Connection)
    Get-View -Id $Id -Server $Connection -Property Name, Parent, Runtime, Config.Product, Config.VsanHostConfig, Vm 3>&1 |
        Write-OutputWithWarnings
}

function Assert-HostReady {
    param($HostView, $Connection)

    if ($HostView.Runtime.ConnectionState -ne 'connected') {
        throw 'Host must be connected to vCenter.'
    }
    if ($HostView.Config.VsanHostConfig.Enabled) {
        throw 'vSAN hosts require a separate remediation workflow.'
    }
    if ($HostView.Parent.Type -eq 'ClusterComputeResource') {
        $cluster = Get-Cluster -Id "ClusterComputeResource-$($HostView.Parent.Value)" -Server $Connection 3>&1 |
            Write-OutputWithWarnings
        if ($cluster.VsanEnabled -or $cluster.BaseImage -or $cluster.HAEnabled) {
            throw 'This workflow does not support vSAN, image-managed, or HA-enabled clusters.'
        }
    }
    if ($HostView.Vm.Count) {
        $vms = @(Get-View -Id $HostView.Vm -Server $Connection -Property Runtime.PowerState 3>&1 | Write-OutputWithWarnings)
        if ($vms.Count -ne $HostView.Vm.Count -or ($vms | Where-Object { $_.Runtime.PowerState -ne 'poweredOff' })) {
            throw 'All registered VMs must be powered off; this workflow does not migrate or shut down VMs.'
        }
    }
}

function Get-DepotTarget {
    param($EsxCli, $Options)

    $profile = $EsxCli.software.sources.profile.get.Invoke(@{
        depot = @($Options.depotPath)
        profile = $Options.profile
    })
    $baseVibs = @(($profile.VIBs -join ',') -split '[,\s]+' | Where-Object { $_ -match '^(?:VMware|VMW)_bootbank_esx-base_' })
    if ($baseVibs.Count -eq 1 -and $baseVibs[0] -match '^(?:VMware|VMW)_bootbank_esx-base_(?<Version>\d+\.\d+\.\d+)-\d+\.\d+\.(?<Build>[1-9]\d*)$') {
        return [PSCustomObject]@{ Version = $Matches.Version; Build = $Matches.Build }
    }
    throw 'Cannot determine the target ESXi version/build from the selected profile: expected one recognizable esx-base VIB.'
}

function Invoke-ProfileUpdate {
    param($EsxCli, $Options, [bool]$DryRun)

    $result = $esxcli.software.profile.update.Invoke(@{
        depot = @($Options.depotPath)
        profile = $Options.profile
        dryrun = $DryRun
    })
    $reboot = $false
    if (-not [bool]::TryParse([string]$result.RebootRequired, [ref]$reboot)) {
        throw 'ESXCLI did not return a recognizable RebootRequired value.'
    }
    $reboot
}

function Wait-UpgradeTask {
    param($TaskId, $Connection)

    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    do {
        $task = Get-View -Id $TaskId -Server $Connection -Property Info.State, Info.Error 3>&1 |
            Write-OutputWithWarnings
        switch ($task.Info.State) {
            'success' { return }
            'error' { throw "vSphere task failed: $($task.Info.Error.LocalizedMessage)" }
        }
        Start-Sleep -Seconds 5
    } while ($timer.Elapsed.TotalMinutes -lt 6)
    throw 'Timed out waiting for the vSphere task; inspect its state in vCenter.'
}

function Wait-VerifiedHost {
    param($Id, $Connection, $Target, $PreviousBoot)

    $timer = [System.Diagnostics.Stopwatch]::StartNew()
    do {
        $current = Get-UpgradeHostView $Id $Connection
        if ($current.Runtime.ConnectionState -eq 'connected' -and
            $current.Runtime.InMaintenanceMode -and
            ($null -eq $PreviousBoot -or $current.Runtime.BootTime -gt $PreviousBoot) -and
            $current.Config.Product.Version -eq $Target.Version -and
            $current.Config.Product.Build -eq $Target.Build) {
            return $current
        }
        Start-Sleep -Seconds 15
    } while ($timer.Elapsed.TotalMinutes -lt 30)
    throw "Host did not reconnect in maintenance mode with depot version $($Target.Version) build $($Target.Build). Last seen: $($current.Runtime.ConnectionState), $($current.Config.Product.Version) build $($current.Config.Product.Build)."
}

$rows = [System.Collections.Generic.List[object]]::new()
$licenseKey = $null
try {
    $request = Read-VCenterRequest
    if ($request.server -isnot [string] -or $request.server -notmatch '\A[a-z0-9][a-z0-9.-]*\z') {
        throw 'Enter exactly one vCenter hostname or IPv4 address.'
    }
    if ($request.confirmed -isnot [bool] -or -not $request.confirmed) {
        throw 'Confirm the upgrade, reboot, and license replacement before running.'
    }
    if ($request.licenseKey -isnot [string] -or
        $request.licenseKey -notmatch '\A(?:[a-z0-9]{5}-){4}[a-z0-9]{5}\z' -or
        $request.licenseKey -eq '00000-00000-00000-00000-00000') {
        throw 'Enter an ESXi license key in five groups of five letters or digits (not the evaluation key).'
    }
    $licenseKey = $request.licenseKey
    if ($request.depotPath -isnot [string] -or
        $request.depotPath -notmatch '\A/vmfs/volumes/[^/\r\n]+/(?:[^/\r\n]+/)*[^/\r\n]+\.zip\z' -or
        $request.depotPath -match '/\.\.?/') {
        throw 'Enter an absolute ESXi datastore path: /vmfs/volumes/DATASTORE/folder/depot.zip.'
    }
    if ($request.profile -isnot [string] -or -not $request.profile.Trim()) {
        throw 'Enter the exact image profile name.'
    }
    if ($request.hosts -isnot [array] -or -not $request.hosts.Count) {
        throw 'Provide an ordered list of ESXi host names.'
    }
    $names = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($name in $request.hosts) {
        if ($name -isnot [string] -or $name -notmatch '\A[a-z0-9][a-z0-9.-]*\z' -or -not $names.Add($name)) {
            throw 'ESXi inventory names must be distinct hostnames or IPv4 addresses.'
        }
    }

    Invoke-VCenterOperation -Request $request -Action {
        param($connection)
        $service = Get-View -Id ServiceInstance -Server $connection 3>&1 | Write-OutputWithWarnings
        if ($service.Content.About.ApiType -ne 'VirtualCenter') {
            throw 'Connect to vCenter, not directly to an ESXi host.'
        }
        $assignmentMgr = Get-VCenterLicenseAssignmentManager $connection $service
        Set-PowerCLIConfiguration -Scope Session -WebOperationTimeoutSeconds 1800 -Confirm:$false 3>&1 |
            Write-OutputWithWarnings | Out-Null
        $inventory = @(Get-VMHost -Server $connection 3>&1 | Write-OutputWithWarnings)

        $target = $null
        $plan = @(
            foreach ($name in $request.hosts) {
                try {
                    $candidates = @($inventory | Where-Object { $_.Name -eq $name })
                    if ($candidates.Count -ne 1) {
                        throw 'Expected exactly one host with this inventory name.'
                    }
                    $vmHost = $candidates[0]
                    $view = Get-UpgradeHostView $vmHost.ExtensionData.MoRef $connection
                    Assert-HostReady $view $connection
                    $esxcli = Get-EsxCli -VMHost $vmHost -Server $connection -V2 3>&1 | Write-OutputWithWarnings
                    $depotTarget = Get-DepotTarget $esxcli $request
                    if ($target -and ($depotTarget.Version -ne $target.Version -or $depotTarget.Build -ne $target.Build)) {
                        throw 'The depot profile resolves to a different ESXi version/build on this host.'
                    }
                    $target = $depotTarget
                    Invoke-ProfileUpdate $esxcli $request $true | Out-Null
                    [PSCustomObject]@{ VMHost = $vmHost; EsxCli = $esxcli }
                }
                catch {
                    throw "Preflight failed for ${name}: $($_.Exception.Message)"
                }
            }
        )

        foreach ($item in $plan) {
            $vmHost = $item.VMHost
            $name = $vmHost.Name
            $id = $vmHost.ExtensionData.MoRef
            $stage = 'entering maintenance mode'
            try {
                $view = Get-UpgradeHostView $id $connection
                Assert-HostReady $view $connection
                if (-not $view.Runtime.InMaintenanceMode) {
                    Wait-UpgradeTask ($view.EnterMaintenanceMode_Task(300, $false, $null)) $connection
                }
                $stage = 'updating the image profile'
                $view = Get-UpgradeHostView $id $connection
                if (-not $view.Runtime.InMaintenanceMode -or $view.Runtime.ConnectionState -ne 'connected' -or
                    -not $view.Runtime.BootTime) {
                    throw 'Host must be connected and in maintenance mode with a known boot time.'
                }
                $previousBoot = $view.Runtime.BootTime
                $reboot = Invoke-ProfileUpdate $item.EsxCli $request $false
                if ($reboot) {
                    $stage = 'requesting a reboot'
                    Wait-UpgradeTask ($view.RebootHost_Task($false)) $connection
                }
                $stage = 'verifying the running ESXi version and build'
                $view = Wait-VerifiedHost $id $connection $target $(if ($reboot) { $previousBoot })

                $stage = 'assigning and verifying the ESXi license'
                Set-VMHost -VMHost $vmHost -Server $connection -LicenseKey $licenseKey -Confirm:$false 3>&1 |
                    Write-OutputWithWarnings | Out-Null
                $assigned = @($assignmentMgr.QueryAssignedLicenses($id.Value) 3>&1 | Write-OutputWithWarnings)
                if (-not ($assigned | Where-Object { $_.AssignedLicense.LicenseKey -eq $licenseKey })) {
                    throw 'vCenter did not report the requested host license.'
                }

                $stage = 'exiting maintenance mode'
                Wait-UpgradeTask ($view.ExitMaintenanceMode_Task(300)) $connection
                $view = Get-UpgradeHostView $id $connection
                if ($view.Runtime.InMaintenanceMode -or $view.Runtime.ConnectionState -ne 'connected') {
                    throw 'vCenter has not confirmed that the host exited maintenance mode and is connected.'
                }
                $rows.Add([PSCustomObject]@{
                    Host = $name
                    Version = $view.Config.Product.Version
                    Build = $view.Config.Product.Build
                    Rebooted = $reboot
                    Status = 'Verified, licensed, and out of maintenance mode'
                })
            }
            catch {
                throw "${name}: failed while $stage. $($_.Exception.Message) No later hosts were changed; inspect this host before retrying."
            }
        }
    }
    [Console]::Out.Write((ConvertTo-Json -InputObject ($rows.ToArray()) -Compress))
}
catch {
    $message = $_.Exception.Message
    if ($licenseKey) {
        $message = $message -replace [regex]::Escape($licenseKey), '[redacted]'
    }
    [Console]::Error.WriteLine($message)
    [Console]::Out.Write((ConvertTo-Json -InputObject ($rows.ToArray()) -Compress))
    exit 1
}
