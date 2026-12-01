import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from license_client import ASSIGN_LICENSE, SCRIPTS_DIR, run_script


ASSIGNED_LICENSES = "vCenter assigned licenses"
SCRIPT = SCRIPTS_DIR / "Get-VCenterLicenses.ps1"
ASSIGN_SCRIPT = SCRIPTS_DIR / "Set-VCenterLicense.ps1"
TEST_KEY = "ABCDE-12345-ABCDE-12345-ABCDE"


class RunScriptTests(unittest.TestCase):
    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_request_and_result(self, which, run):
        license_info = {
            "Name": "Example",
            "LicenseKey": "key",
            "Total": 10,
            "Used": 2,
            "ExpirationDate": None,
        }
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps([license_info]), "")
        self.assertEqual(run_script(ASSIGNED_LICENSES, "vc", "user", "secret"), ([license_info], ""))
        args, kwargs = run.call_args
        self.assertEqual(Path(args[0][-1]), SCRIPT)
        self.assertNotIn("secret", args[0])
        self.assertEqual(json.loads(kwargs["input"])["password"], "secret")

    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_error_redacts_password(self, which, run):
        run.return_value = subprocess.CompletedProcess([], 1, "", "error secret")
        with self.assertRaisesRegex(RuntimeError, r"error \[redacted\]"):
            run_script(ASSIGNED_LICENSES, "vc", "user", "secret")

    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_rejects_unexpected_result(self, which, run):
        run.return_value = subprocess.CompletedProcess([], 0, '{"Name":"Example"}', "")
        with self.assertRaisesRegex(RuntimeError, "unexpected result format"):
            run_script(ASSIGNED_LICENSES, "vc", "user", "secret")

    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_assignment_sends_key_via_stdin_and_redacts_diagnostics(self, which, run):
        run.return_value = subprocess.CompletedProcess(
            [], 1, "", f"vCenter rejected {TEST_KEY.lower()}"
        )
        with self.assertRaisesRegex(RuntimeError, r"vCenter rejected \[redacted\]"):
            run_script(ASSIGN_LICENSE, "vc", "user", "secret", license_key=TEST_KEY, confirmed=True)
        args, kwargs = run.call_args
        self.assertEqual(Path(args[0][-1]), ASSIGN_SCRIPT)
        self.assertNotIn(TEST_KEY, args[0])
        request = json.loads(kwargs["input"])
        self.assertEqual(request["licenseKey"], TEST_KEY)
        self.assertIs(request["confirmed"], True)


@unittest.skipUnless(shutil.which("pwsh") or shutil.which("powershell"), "PowerShell required")
class PowerShellIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.executable = shutil.which("pwsh") or shutil.which("powershell")
        module = r"""
function Connect-VIServer {
    [CmdletBinding()] param($Server, $Credential, [switch]$NotDefault)
    Write-Warning 'test warning'
    $script:server = $Server
    return 'connection'
}
function Get-View {
    [CmdletBinding()] param($Id, $Server)
    if ($Id -eq 'ServiceInstance') {
        return @{ Content = @{
            LicenseManager = 'manager'
            About = @{ InstanceUuid = "uuid-$script:server" }
        } }
    }
    if ($Id -eq 'manager') {
        return @{
            LicenseAssignmentManager = 'assignment-manager'
            Licenses = @([PSCustomObject]@{ Name = 'Unassigned inventory license' })
        }
    }
    if ($Id -ne 'assignment-manager') {
        throw "Unexpected view: $Id"
    }
    $manager = [PSCustomObject]@{ ExpectedUuid = "uuid-$script:server"; AppliedKey = $null }
    $manager | Add-Member -MemberType ScriptMethod -Name QueryAssignedLicenses -Value {
        param($EntityId)
        if ($EntityId -ne $this.ExpectedUuid) {
            throw "Unexpected entity ID: $EntityId"
        }
        if ($this.AppliedKey) {
            return [PSCustomObject]@{
                AssignedLicense = [PSCustomObject]@{ LicenseKey = $this.AppliedKey }
            }
        }
        if ($EntityId -in @('uuid-empty', 'uuid-stale')) {
            return @()
        }
        if ($EntityId -eq 'uuid-eval') {
            return [PSCustomObject]@{
                AssignedLicense = [PSCustomObject]@{
                    EditionKey = 'eval'; LicenseKey = '00000-00000-00000-00000-00000'
                }
            }
        }
        $properties = @()
        if ($EntityId -eq 'uuid-vc1') {
            $properties = @([PSCustomObject]@{ Key = 'expirationDate'; Value = '2027-01-01' })
        }
        return [PSCustomObject]@{
            AssignedLicense = [PSCustomObject]@{
                Name = "Assigned to $EntityId"; LicenseKey = 'key'; EditionKey = 'commercial'
                Total = 10; Used = 3
                Properties = $properties
            }
        }
    }
    $manager | Add-Member -MemberType ScriptMethod -Name UpdateAssignedLicense -Value {
        param($EntityId, $LicenseKey, $DisplayName)
        [Console]::Error.WriteLine('update called')
        if ($EntityId -ne $this.ExpectedUuid -or $EntityId -notin @('uuid-eval', 'uuid-empty', 'uuid-stale')) {
            throw 'Unexpected write target'
        }
        if ($LicenseKey -ne 'ABCDE-12345-ABCDE-12345-ABCDE') {
            throw 'Unexpected license key'
        }
        if ($EntityId -ne 'uuid-stale') {
            $this.AppliedKey = $LicenseKey
        }
        return [PSCustomObject]@{ LicenseKey = $LicenseKey }
    }
    return $manager
}
function Disconnect-VIServer {
    [CmdletBinding(SupportsShouldProcess)] param($Server)
}
"""
        temporary_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_dir.cleanup)
        temp = temporary_dir.name
        module_dir = Path(temp) / "VMware.VimAutomation.Core"
        module_dir.mkdir()
        (module_dir / "VMware.VimAutomation.Core.psm1").write_text(module, encoding="utf-8")
        self.env = os.environ.copy()
        self.env["PSModulePath"] = temp + os.pathsep + self.env.get("PSModulePath", "")

    def run_powershell(self, script, server, **fields):
        return subprocess.run(
            [self.executable, "-NoProfile", "-NonInteractive", "-File", str(script)],
            input=json.dumps({"server": server, "username": "user", "password": "secret", **fields}),
            capture_output=True,
            encoding="utf-8",
            env=self.env,
            timeout=30,
        )

    def test_queries_only_vcenter_assignment_and_handles_unlicensed_vcenter(self):
        for server, expected_date in (("vc1", "2027-01-01"), ("vc2", None), ("empty", None)):
            with self.subTest(server=server):
                result = self.run_powershell(SCRIPT, server)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("test warning", result.stderr)
                expected = [] if server == "empty" else [{
                    "Name": f"Assigned to uuid-{server}",
                    "LicenseKey": "key",
                    "Total": 10,
                    "Used": 3,
                    "ExpirationDate": expected_date,
                }]
                self.assertEqual(json.loads(result.stdout), expected)

    def test_assigns_only_to_unlicensed_or_evaluation_vcenter(self):
        for server in ("empty", "eval"):
            with self.subTest(server=server):
                result = self.run_powershell(ASSIGN_SCRIPT, server, licenseKey=TEST_KEY, confirmed=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("update called", result.stderr)
                self.assertEqual(json.loads(result.stdout), [{"Status": "License assigned"}])

    def test_rejects_paid_license_unconfirmed_and_multi_target_requests(self):
        for server, confirmed, error in (
            ("vc1", True, "already has a non-evaluation"),
            ("empty", False, "must be explicitly confirmed"),
            ("vc1,vc2", True, "exactly one vCenter"),
        ):
            with self.subTest(server=server, confirmed=confirmed):
                result = self.run_powershell(ASSIGN_SCRIPT, server, licenseKey=TEST_KEY, confirmed=confirmed)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertNotIn("update called", result.stderr)

    def test_requires_readback_confirmation(self):
        result = self.run_powershell(ASSIGN_SCRIPT, "stale", licenseKey=TEST_KEY, confirmed=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not confirm the requested assignment", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
