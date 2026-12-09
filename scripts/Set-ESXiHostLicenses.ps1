. "$PSScriptRoot\VCenterConnection.ps1"

function Protect-LicenseDiagnostic($Message) {
    if ($key) { $Message = $Message -replace [regex]::Escape($key), '[redacted]' }
    if ($password) { $Message = $Message.Replace($password, '[redacted]') }
    $Message
}

$key = $null
$password = $null
try {
    $request = [Console]::In.ReadToEnd() | ConvertFrom-Json
    if ($request.username -isnot [string] -or [string]::IsNullOrWhiteSpace($request.username) -or
        $request.password -isnot [string] -or -not $request.password) {
        throw 'Enter an ESXi username and password.'
    }
    $password = $request.password
    if ($request.licenseKey -isnot [string] -or $request.licenseKey -notmatch '\A(?:[a-z0-9]{5}-){4}[a-z0-9]{5}\z' -or
        $request.licenseKey -eq '00000-00000-00000-00000-00000') {
        throw 'Enter an ESXi license key in five groups of five letters or digits (not the evaluation key).'
    }
    $key = $request.licenseKey
    if ($request.confirmed -isnot [bool] -or -not $request.confirmed) {
        throw 'Confirm assignment and replacement of existing ESXi licenses before running.'
    }
    Assert-ESXiAddresses $request.hosts
    Import-Module VMware.VimAutomation.Core 3>&1 | Write-OutputWithWarnings | Out-Null
    $secure = ConvertTo-SecureString $password -AsPlainText -Force
    $credential = [System.Management.Automation.PSCredential]::new($request.username, $secure)
    $request.password = $null

    $rows = @(
        foreach ($address in $request.hosts) {
            $connection = $null
            $status = 'Already assigned'
            $detail = ''
            $stage = 'connecting and reading the host license'
            try {
                $connection = Connect-VIServer -Server $address -Credential $credential -NotDefault 3>&1 |
                    Write-OutputWithWarnings
                $service = Get-View -Id ServiceInstance -Server $connection 3>&1 | Write-OutputWithWarnings
                if ($service.Content.About.ApiType -ne 'HostAgent') { throw 'Expected a direct ESXi endpoint, not vCenter.' }
                $managerId = $service.Content.LicenseManager
                if (-not $managerId) { throw 'ESXi did not report a License Manager.' }
                $manager = Get-View -Id $managerId -Server $connection -Property Licenses 3>&1 |
                    Write-OutputWithWarnings
                if ($manager.Licenses.LicenseKey -notcontains $key) {
                    $stage = 'updating the host license'
                    $manager.UpdateLicense($key, $null) 3>&1 | Write-OutputWithWarnings | Out-Null
                    $stage = 'verifying the host license'
                    $current = Get-View -Id $managerId -Server $connection -Property Licenses 3>&1 |
                        Write-OutputWithWarnings
                    if ($current.Licenses.LicenseKey -notcontains $key) {
                        throw 'ESXi did not report the requested key. Check the host before retrying.'
                    }
                    $status = 'Assigned'
                }
            }
            catch {
                $status = 'Failed'
                $detail = Protect-LicenseDiagnostic "Failed while $stage. $($_.Exception.Message)"
            }
            finally {
                if ($connection) {
                    Disconnect-VIServer -Server $connection -Confirm:$false -ErrorAction Continue 3>&1 |
                        Write-OutputWithWarnings | Out-Null
                }
            }
            [PSCustomObject]@{ Host = $address; Status = $status; Details = $detail }
        }
    )
    [Console]::Out.Write((ConvertTo-Json -InputObject $rows -Compress))
}
catch {
    [Console]::Error.WriteLine((Protect-LicenseDiagnostic $_.Exception.Message))
    exit 1
}
