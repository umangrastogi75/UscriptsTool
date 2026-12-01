import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from license_client import SCRIPTS_DIR, UPGRADE_ESXI, UpgradeFailed, UpgradeOptions, run_script


KEY = "ABCDE-12345-ABCDE-12345-ABCDE"
OPTIONS = UpgradeOptions(
    ["esx1", "esx2", "esx3"], "/vmfs/volumes/shared/offline.zip", "Test-Profile"
)


class UpgradeRunnerTests(unittest.TestCase):
    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_partial_report_preserves_completed_hosts_and_redacts_key(self, which, run):
        complete = {
            "Host": "esx1", "Version": "8.0.3", "Build": "12345678", "Rebooted": True, "Status": "Completed"
        }
        run.return_value = subprocess.CompletedProcess([], 1, json.dumps([complete]), f"ESXi rejected {KEY}")
        with self.assertRaisesRegex(UpgradeFailed, r"ESXi rejected \[redacted\]") as error:
            run_script(
                UPGRADE_ESXI, "vc", "admin", "secret", license_key=KEY, confirmed=True, upgrade=OPTIONS
            )
        self.assertEqual(error.exception.completed, [complete])
        args, kwargs = run.call_args
        self.assertNotIn(KEY, args[0])
        self.assertIsNone(kwargs["timeout"])
        request = json.loads(kwargs["input"])
        self.assertEqual(request["hosts"], OPTIONS.hosts)
        self.assertNotIn("expectedVersion", request)
        self.assertNotIn("expectedBuild", request)


POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


@unittest.skipUnless(POWERSHELL, "PowerShell required")
class UpgradePowerShellTests(unittest.TestCase):
    def run_upgrade(self, scenario):
        module = r"""
function Log($Message) { Add-Content -LiteralPath $env:ESXI_TEST_LOG -Value $Message }
function Connect-VIServer {
    [CmdletBinding()] param($Server, $Credential, [switch]$NotDefault)
    if ($Server -ne 'vc') { throw 'Unexpected vCenter' }
    'vc'
}
function Disconnect-VIServer { [CmdletBinding(SupportsShouldProcess)] param($Server) }
function Set-PowerCLIConfiguration { [CmdletBinding(SupportsShouldProcess)] param($Scope, $WebOperationTimeoutSeconds) }
function Get-VMHost {
    [CmdletBinding()] param($Server)
    $script:state = @{}
    foreach ($name in 'esx3', 'esx1', 'esx2') {
        $script:state[$name] = [PSCustomObject]@{
            Maint = $false; Reboot = $false; Upgraded = $false; Pending = 0; Licensed = $false
        }
        [PSCustomObject]@{ Name = $name; ExtensionData = @{ MoRef = [PSCustomObject]@{ Value = $name } } }
    }
}
function Get-View {
    [CmdletBinding()] param($Id, $Server, $Property)
    if ($Id -eq 'ServiceInstance') {
        return @{ Content = @{ About = @{ ApiType = 'VirtualCenter' }; LicenseManager = 'licenses' } }
    }
    if ($Id -eq 'licenses') { return @{ LicenseAssignmentManager = 'assignments' } }
    if ($Id -eq 'assignments') {
        $manager = [PSCustomObject]@{}
        $manager | Add-Member ScriptMethod QueryAssignedLicenses {
            param($Name)
            Log "$Name license check"
            if ($script:state[$Name].Licensed) {
                return @{ AssignedLicense = @{ LicenseKey = 'ABCDE-12345-ABCDE-12345-ABCDE' } }
            }
        }
        return $manager
    }
    if ($Id -eq 'success-task') { return @{ Info = @{ State = 'success' } } }
    if ($Id -eq 'running-vm') { return @{ Runtime = @{ PowerState = 'poweredOn' } } }
    $name = $Id.Value
    $s = $script:state[$name]
    $version = if ($s.Upgraded) { '8.0.3' } else { '8.0.2' }
    $build = if ($s.Upgraded) { '12345678' } else { '11111111' }
    $status = if ($s.Pending -eq 2) { 'notResponding' } else { 'connected' }
    $boot = if ($s.Reboot -and $s.Pending -ne 2) { [datetime]'2026-02-01' } else { [datetime]'2026-01-01' }
    Log "$name view $status $version $build"
    $view = [PSCustomObject]@{
        Name = $name
        Vm = $(if ($name -eq 'esx2' -and $env:ESXI_TEST_SCENARIO -eq 'workload') { 'running-vm' })
        Runtime = @{ InMaintenanceMode = $s.Maint; ConnectionState = $status; BootTime = $boot }
        Config = @{ Product = @{ Version = $version; Build = $build }; VsanHostConfig = @{ Enabled = $false } }
        Parent = @{ Type = 'ComputeResource' }
    }
    $view | Add-Member ScriptMethod EnterMaintenanceMode_Task {
        param($Timeout, $Evacuate, $Spec)
        if ($Evacuate) { throw 'Unexpected evacuation' }
        Log "$($this.Name) enter"
        $script:state[$this.Name].Maint = $true
        'success-task'
    }
    $view | Add-Member ScriptMethod RebootHost_Task {
        param($Force)
        if ($Force) { throw 'Unexpected forced reboot' }
        Log "$($this.Name) reboot"
        $script:state[$this.Name].Reboot = $true
        $script:state[$this.Name].Pending = 2
        'success-task'
    }
    $view | Add-Member ScriptMethod ExitMaintenanceMode_Task {
        param($Timeout)
        if (-not $script:state[$this.Name].Licensed) { throw 'Exited before licensing' }
        Log "$($this.Name) exit"
        $script:state[$this.Name].Maint = $false
        'success-task'
    }
    return $view
}
function Get-EsxCli {
    [CmdletBinding()] param($VMHost, $Server, [switch]$V2)
    $method = [PSCustomObject]@{ Name = $VMHost.Name }
    $method | Add-Member ScriptMethod Invoke {
        param($Arguments)
        if ($Arguments.depot[0] -ne '/vmfs/volumes/shared/offline.zip' -or
            $Arguments.profile -ne 'Test-Profile') { throw 'Unexpected profile/depot' }
        if ($Arguments.dryrun) {
            Log "$($this.Name) dry-run"
        } else {
            Log "$($this.Name) update"
            $s = $script:state[$this.Name]
            if (-not $s.Maint) { throw 'Update started outside maintenance mode' }
            if ($this.Name -ne 'esx1') { $s.Upgraded = $true }
        }
        return @{ RebootRequired = ($this.Name -eq 'esx1') }
    }
    $getProfile = [PSCustomObject]@{ Name = $VMHost.Name }
    $getProfile | Add-Member ScriptMethod Invoke {
        param($Arguments)
        if ($Arguments.depot[0] -ne '/vmfs/volumes/shared/offline.zip' -or
            $Arguments.profile -ne 'Test-Profile') { throw 'Unexpected profile/depot' }
        $extra = 'VMware_bootbank_esx-update_8.0.3-0.50.11111111'
        if ($this.Name -eq 'esx2' -and $env:ESXI_TEST_SCENARIO -eq 'unknown-target') {
            return @{ VIBs = $extra }
        }
        if ($this.Name -eq 'esx2' -and $env:ESXI_TEST_SCENARIO -eq 'different-target') {
            return @{ VIBs = @($extra, 'VMware_bootbank_esx-base_8.0.3-0.60.87654321') }
        }
        return @{ VIBs = "$extra, VMware_bootbank_esx-base_8.0.3-0.60.12345678" }
    }
    return @{ software = @{
        profile = @{ update = $method }
        sources = @{ profile = @{ get = $getProfile } }
    } }
}
function Start-Sleep {
    [CmdletBinding()] param($Seconds)
    foreach ($s in $script:state.Values) {
        if ($s.Pending) {
            $s.Pending--
            if (-not $s.Pending) { $s.Upgraded = $true }
        }
    }
}
function Set-VMHost {
    [CmdletBinding(SupportsShouldProcess)] param($VMHost, $Server, $LicenseKey)
    $name = $VMHost.Name
    Log "$name license"
    if (-not $script:state[$name].Upgraded -or $script:state[$name].Pending) {
        throw 'Licensed before host was ready'
    }
    if ($LicenseKey -ne 'ABCDE-12345-ABCDE-12345-ABCDE') { throw 'Unexpected license key' }
    $script:state[$name].Licensed = -not ($name -eq 'esx2' -and $env:ESXI_TEST_SCENARIO -eq 'license-failure')
}
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module_dir = root / "VMware.VimAutomation.Core"
            module_dir.mkdir()
            (module_dir / "VMware.VimAutomation.Core.psm1").write_text(module, encoding="utf-8")
            log = root / "events.txt"
            env = dict(os.environ, ESXI_TEST_LOG=str(log), ESXI_TEST_SCENARIO=scenario)
            env["PSModulePath"] = temp + os.pathsep + env.get("PSModulePath", "")
            result = subprocess.run(
                [POWERSHELL, "-NoProfile", "-NonInteractive", "-File", str(SCRIPTS_DIR / "Update-ESXiHosts.ps1")],
                input=json.dumps({
                    "server": "vc", "username": "admin", "password": "secret", "confirmed": True,
                    "hosts": OPTIONS.hosts, "depotPath": OPTIONS.depot_path, "profile": OPTIONS.profile,
                    "licenseKey": KEY,
                }),
                capture_output=True,
                encoding="utf-8",
                env=env,
                timeout=30,
            )
            return result, log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_all_hosts_are_preflighted_then_upgraded_sequentially(self):
        result, events = self.run_upgrade("success")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            [event for event in events if " view " not in event],
            [
                "esx1 dry-run", "esx2 dry-run", "esx3 dry-run",
                "esx1 enter", "esx1 update", "esx1 reboot", "esx1 license", "esx1 license check", "esx1 exit",
                "esx2 enter", "esx2 update", "esx2 license", "esx2 license check", "esx2 exit",
                "esx3 enter", "esx3 update", "esx3 license", "esx3 license check", "esx3 exit",
            ],
        )
        start = events.index("esx1 reboot")
        end = events.index("esx1 license")
        self.assertEqual(
            events[start + 1:end],
            [
                "esx1 view notResponding 8.0.2 11111111",
                "esx1 view connected 8.0.2 11111111",
                "esx1 view connected 8.0.3 12345678",
            ],
        )
        self.assertEqual(
            [(row["Host"], row["Build"], row["Rebooted"]) for row in json.loads(result.stdout)],
            [("esx1", "12345678", True), ("esx2", "12345678", False), ("esx3", "12345678", False)],
        )

    def test_license_failure_leaves_host_in_maintenance_and_stops_batch(self):
        result, events = self.run_upgrade("license-failure")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("esx2: failed while assigning and verifying", result.stderr)
        self.assertNotIn("esx2 exit", events)
        self.assertNotIn("esx3 enter", events)
        self.assertEqual([row["Host"] for row in json.loads(result.stdout)], ["esx1"])

    def test_powered_on_vm_blocks_all_writes(self):
        result, events = self.run_upgrade("workload")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Preflight failed for esx2", result.stderr)
        self.assertFalse(any(event.endswith((" enter", " update", " license")) for event in events))
        self.assertEqual(json.loads(result.stdout), [])

    def test_missing_or_inconsistent_depot_version_blocks_all_writes(self):
        for scenario, reason in (
            ("unknown-target", "Cannot determine the target"),
            ("different-target", "different ESXi version/build"),
        ):
            with self.subTest(scenario=scenario):
                result, events = self.run_upgrade(scenario)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Preflight failed for esx2:", result.stderr)
                self.assertIn(reason, result.stderr)
                self.assertFalse(any(event.endswith((" enter", " update", " license")) for event in events))
