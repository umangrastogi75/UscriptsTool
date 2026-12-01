. "$PSScriptRoot\VCenterConnection.ps1"

try {
    $request = Read-VCenterRequest
    $licenses = @(
        Invoke-VCenterLicenseOperation -Request $request -Operation {
            param($assignmentMgr, $instanceUuid)
            $assignments = $assignmentMgr.QueryAssignedLicenses($instanceUuid) 3>&1 | Write-OutputWithWarnings
            foreach ($assignment in $assignments) {
                $license = $assignment.AssignedLicense
                $expiration = @($license.Properties | Where-Object { $_.Key -eq 'expirationDate' } | Select-Object -ExpandProperty Value -First 1)
                [PSCustomObject]@{
                    Name = $license.Name
                    LicenseKey = $license.LicenseKey
                    Total = $license.Total
                    Used = $license.Used
                    ExpirationDate = if ($expiration.Count) { $expiration[0] } else { $null }
                }
            }
        }
    )
    $json = ConvertTo-Json -InputObject $licenses -Depth 5 -Compress
    [Console]::Out.Write($json)
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 1
}
