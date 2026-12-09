. "$PSScriptRoot\VCenterConnection.ps1"

$licenseKey = $null
try {
    $request = Read-VCenterRequest
    if ($request.server -isnot [string] -or $request.server -notmatch '\A[a-z0-9][a-z0-9.-]*\z') {
        throw 'Enter exactly one vCenter hostname or IPv4 address.'
    }
    if ($request.confirmed -isnot [bool] -or -not $request.confirmed) {
        throw 'License assignment must be explicitly confirmed.'
    }
    $evaluationKey = '00000-00000-00000-00000-00000'
    if ($request.licenseKey -isnot [string] -or
        $request.licenseKey -notmatch '\A(?:[a-z0-9]{5}-){4}[a-z0-9]{5}\z' -or
        $request.licenseKey -eq $evaluationKey) {
        throw 'Enter a vCenter license key in five groups of five letters or digits.'
    }
    $licenseKey = $request.licenseKey

    $rows = @(
        Invoke-VCenterLicenseOperation -Request $request -Operation {
            param($assignmentMgr, $instanceUuid, $licenseMgr)
            $existing = $assignmentMgr.QueryAssignedLicenses($instanceUuid) 3>&1 | Write-OutputWithWarnings
            foreach ($assignment in $existing) {
                $license = $assignment.AssignedLicense
                if ($license.EditionKey -notin @('eval', 'vcEval') -or $license.LicenseKey -ne $evaluationKey) {
                    throw 'Assignment blocked: this vCenter already has a non-evaluation or unrecognized license.'
                }
            }

            if ($licenseMgr.Licenses.LicenseKey -notcontains $licenseKey) {
                try {
                    $added = $licenseMgr.AddLicense($licenseKey, $null) 3>&1 | Write-OutputWithWarnings
                }
                catch {
                    throw "Could not add the license to vCenter inventory: $($_.Exception.Message)"
                }
                if ($added.LicenseKey -ne $licenseKey) {
                    throw 'vCenter did not confirm adding the license to inventory. No assignment was attempted.'
                }
            }

            try {
                $assignmentMgr.UpdateAssignedLicense($instanceUuid, $licenseKey, $null) 3>&1 |
                    Write-OutputWithWarnings | Out-Null
            }
            catch {
                throw "Could not assign the inventory license to this vCenter. Check key compatibility and available capacity. vCenter reported: $($_.Exception.Message)"
            }
            $current = $assignmentMgr.QueryAssignedLicenses($instanceUuid) 3>&1 | Write-OutputWithWarnings
            foreach ($assignment in $current) {
                if ($assignment.AssignedLicense.LicenseKey -eq $licenseKey) {
                    [PSCustomObject]@{ Status = 'License assigned' }
                    return
                }
            }
            throw 'vCenter did not confirm the requested assignment. Check the current license before retrying.'
        }
    )
    [Console]::Out.Write((ConvertTo-Json -InputObject $rows -Compress))
}
catch {
    $message = $_.Exception.Message
    if ($licenseKey) {
        $message = $message -replace [regex]::Escape($licenseKey), '[redacted]'
    }
    [Console]::Error.WriteLine($message)
    exit 1
}
