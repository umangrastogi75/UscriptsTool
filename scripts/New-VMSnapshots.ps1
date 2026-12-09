. "$PSScriptRoot\VCenterConnection.ps1"

try {
    $request = Read-VCenterRequest
    if ($request.server -isnot [string] -or $request.server -notmatch '\A[a-z0-9][a-z0-9.-]*\z') {
        throw 'Enter exactly one vCenter hostname or IPv4 address.'
    }
    if ($request.vmNames -isnot [array] -or -not $request.vmNames.Count -or
        $request.snapshotName -isnot [string] -or [string]::IsNullOrWhiteSpace($request.snapshotName)) {
        throw 'Provide at least one VM name and a snapshot name.'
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

            $inventory = Get-VM -Server $connection 3>&1 | Write-OutputWithWarnings
            foreach ($name in $request.vmNames) {
                $candidates = @($inventory | Where-Object { [string]::Equals($_.Name, $name, [StringComparison]::OrdinalIgnoreCase) })
                $status = 'Skipped'
                if ($candidates.Count -eq 0) {
                    $detail = 'No VM found with this exact inventory name.'
                } elseif ($candidates.Count -gt 1) {
                    $detail = 'More than one VM has this inventory name; no snapshot was attempted.'
                } else {
                    try {
                        New-Snapshot -VM $candidates[0] -Server $connection -Name $request.snapshotName -Memory:$false -Quiesce:$false -RunAsync:$false -WhatIf:$false -Confirm:$false 3>&1 |
                            Write-OutputWithWarnings | Out-Null
                        $status = 'Created'
                        $detail = ''
                    }
                    catch {
                        $status = 'Failed'
                        $detail = $_.Exception.Message.Replace($password, '[redacted]')
                    }
                }
                [PSCustomObject]@{ VM = $name; Snapshot = $request.snapshotName; Status = $status; Details = $detail }
            }
        }
    )
    [Console]::Out.Write((ConvertTo-Json -InputObject $rows -Compress))
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
