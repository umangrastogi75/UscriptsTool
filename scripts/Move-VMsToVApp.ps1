. "$PSScriptRoot\VCenterConnection.ps1"

try {
    $request = Read-VCenterRequest
    if ($request.server -isnot [string] -or $request.server -notmatch '\A[a-z0-9][a-z0-9.-]*\z') {
        throw 'Enter exactly one vCenter hostname or IPv4 address.'
    }
    if ($request.vmNames -isnot [array] -or -not $request.vmNames.Count -or
        $request.vAppName -isnot [string] -or [string]::IsNullOrWhiteSpace($request.vAppName)) {
        throw 'Provide at least one VM name and a destination vApp name.'
    }
    $names = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($name in $request.vmNames) {
        if ($name -isnot [string] -or [string]::IsNullOrWhiteSpace($name) -or -not $names.Add($name)) {
            throw 'Provide distinct, non-empty VM inventory names.'
        }
    }

    $password = $request.password
    $rows = @(
        Invoke-VCenterOperation -Request $request -Action {
            param($connection)

            $destinations = @(Get-VApp -Server $connection 3>&1 | Write-OutputWithWarnings |
                Where-Object { [string]::Equals($_.Name, $request.vAppName, [StringComparison]::OrdinalIgnoreCase) })
            if ($destinations.Count -eq 0) {
                throw 'No vApp found with this exact inventory name. No VMs were moved.'
            }
            if ($destinations.Count -gt 1) {
                throw 'More than one vApp has this inventory name. No VMs were moved.'
            }
            $destination = $destinations[0].ExtensionData
            $inventory = Get-VM -Server $connection 3>&1 | Write-OutputWithWarnings
            foreach ($name in $request.vmNames) {
                $candidates = @($inventory | Where-Object { [string]::Equals($_.Name, $name, [StringComparison]::OrdinalIgnoreCase) })
                $status = 'Skipped'
                if ($candidates.Count -eq 0) {
                    $detail = 'No VM found with this exact inventory name.'
                } elseif ($candidates.Count -gt 1) {
                    $detail = 'More than one VM has this inventory name; no move was attempted.'
                } else {
                    try {
                        $vmId = $candidates[0].ExtensionData.MoRef
                        $vm = Get-View -Id $vmId -Property ParentVApp -Server $connection 3>&1 | Write-OutputWithWarnings
                        if ($vm.ParentVApp.Value -eq $destination.MoRef.Value) {
                            $detail = 'VM is already directly in this vApp.'
                        } else {
                            $destination.MoveIntoResourcePool(@($vmId))
                            $vm = Get-View -Id $vmId -Property ParentVApp -Server $connection 3>&1 | Write-OutputWithWarnings
                            if ($vm.ParentVApp.Value -ne $destination.MoRef.Value) {
                                throw 'vCenter did not confirm membership in the destination vApp. Check inventory before retrying.'
                            }
                            $status = 'Moved'
                            $detail = ''
                        }
                    }
                    catch {
                        $status = 'Failed'
                        $detail = $_.Exception.Message.Replace($password, '[redacted]')
                    }
                }
                [PSCustomObject]@{ VM = $name; vApp = $destinations[0].Name; Status = $status; Details = $detail }
            }
        }
    )
    [Console]::Out.Write((ConvertTo-Json -InputObject $rows -Compress))
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
