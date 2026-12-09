import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from license_client import ASSIGN_LICENSE, MOVE_VMS_TO_VAPP, SCRIPTS_DIR, VAppMoveOptions, run_script


ASSIGN_SCRIPT = SCRIPTS_DIR / "Set-VCenterLicense.ps1"
VAPP_MOVE_SCRIPT = SCRIPTS_DIR / "Move-VMsToVApp.ps1"
TEST_KEY = "ABCDE-12345-ABCDE-12345-ABCDE"


class RunScriptTests(unittest.TestCase):
    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_request_and_result(self, which, run):
        license_info = {"Status": "License assigned"}
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps([license_info]), "")
        self.assertEqual(run_script(ASSIGN_LICENSE, "vc", "user", "secret"), ([license_info], ""))
        args, kwargs = run.call_args
        self.assertEqual(Path(args[0][-1]), ASSIGN_SCRIPT)
        self.assertNotIn("secret", args[0])
        self.assertEqual(json.loads(kwargs["input"])["password"], "secret")

    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_error_redacts_password(self, which, run):
        run.return_value = subprocess.CompletedProcess([], 1, "", "error secret")
        with self.assertRaisesRegex(RuntimeError, r"error \[redacted\]"):
            run_script(ASSIGN_LICENSE, "vc", "user", "secret")

    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_rejects_unexpected_result(self, which, run):
        run.return_value = subprocess.CompletedProcess([], 0, '{"Name":"Example"}', "")
        with self.assertRaisesRegex(RuntimeError, "unexpected result format"):
            run_script(ASSIGN_LICENSE, "vc", "user", "secret")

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

    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_vapp_move_sends_targets_and_reads_result(self, which, run):
        rows = [{"VM": "app[1]", "vApp": "Production", "Status": "Moved", "Details": ""}]
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps(rows), "")
        self.assertEqual(
            run_script(
                MOVE_VMS_TO_VAPP, "vc", "user", "secret",
                vapp_move=VAppMoveOptions(["app[1]"], "Production"),
            ),
            (rows, ""),
        )
        args, kwargs = run.call_args
        self.assertEqual(Path(args[0][-1]), VAPP_MOVE_SCRIPT)
        self.assertEqual(json.loads(kwargs["input"]), {
            "server": "vc", "username": "user", "password": "secret",
            "vmNames": ["app[1]"], "vAppName": "Production",
        })


@unittest.skipUnless(shutil.which("pwsh") or shutil.which("powershell"), "PowerShell required")
class PowerShellIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.executable = shutil.which("pwsh") or shutil.which("powershell")
        module = r"""
function Connect-VIServer {
    [CmdletBinding()] param($Server, $Credential, [switch]$NotDefault)
    Write-Warning 'test warning'
    $script:server = $Server
    $script:hostKey = if ($Server -eq '192.0.2.3') { 'ABCDE-12345-ABCDE-12345-ABCDE' } else { 'previous-paid-key' }
    $script:registeredKey = if ($Server -eq 'eval') { 'ABCDE-12345-ABCDE-12345-ABCDE' }
    return 'connection'
}
function Get-View {
    [CmdletBinding()] param($Id, $Server, $Property)
    if ($Property -eq 'ParentVApp') {
        if ($Server -ne 'connection') { throw 'Expected an explicit vCenter connection' }
        return @{ ParentVApp = $script:parents[$Id] }
    }
    if ($Id -eq 'ServiceInstance') {
        if ($script:server -like '192.0.2.*') {
            return @{ Content = @{ About = @{ ApiType = 'HostAgent' }; LicenseManager = 'host-manager' } }
        }
        return @{ Content = @{
            LicenseManager = 'manager'
            About = @{ InstanceUuid = "uuid-$script:server" }
        } }
    }
    if ($Id -eq 'host-manager') {
        $hostManager = [PSCustomObject]@{ Licenses = @(@{ LicenseKey = $script:hostKey }) }
        $hostManager | Add-Member ScriptMethod UpdateLicense {
            param($LicenseKey, $Labels)
            [Console]::Error.WriteLine("host update $script:server")
            if ($script:server -eq '192.0.2.2') { throw "Rejected $LicenseKey (secret)" }
            if ($script:server -ne '192.0.2.4') { $script:hostKey = $LicenseKey }
        }
        return $hostManager
    }
    if ($Id -eq 'manager') {
        $inventory = [PSCustomObject]@{
            LicenseAssignmentManager = 'assignment-manager'
            Licenses = if ($script:registeredKey) { @(@{ LicenseKey = $script:registeredKey }) }
        }
        $inventory | Add-Member -MemberType ScriptMethod -Name AddLicense -Value {
            param($LicenseKey, $Labels)
            [Console]::Error.WriteLine('add called')
            if ($script:registeredKey) { throw 'Duplicate registration attempted' }
            if ($script:server -eq 'rejected' -or $LicenseKey -ne 'ABCDE-12345-ABCDE-12345-ABCDE') {
                throw "A specified parameter was not correct: licenseKey ($LicenseKey)"
            }
            $script:registeredKey = $LicenseKey
            return @{ LicenseKey = $LicenseKey }
        }
        return $inventory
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
        if ($EntityId -in @('uuid-empty', 'uuid-stale', 'uuid-rejected')) {
            return @()
        }
        if ($EntityId -in @('uuid-eval', 'uuid-vceval', 'uuid-unknown-edition', 'uuid-nonzero-eval')) {
            $edition = switch ($EntityId) {
                'uuid-eval' { 'eval' }
                'uuid-unknown-edition' { 'unknown' }
                default { 'vcEval' }
            }
            $key = if ($EntityId -eq 'uuid-nonzero-eval') { 'BBBBB-22222-BBBBB-22222-BBBBB' } else { '00000-00000-00000-00000-00000' }
            return [PSCustomObject]@{
                AssignedLicense = [PSCustomObject]@{
                    EditionKey = $edition; LicenseKey = $key
                }
            }
        }
        return [PSCustomObject]@{
            AssignedLicense = [PSCustomObject]@{
                LicenseKey = 'key'; EditionKey = 'commercial'
            }
        }
    }
    $manager | Add-Member -MemberType ScriptMethod -Name UpdateAssignedLicense -Value {
        param($EntityId, $LicenseKey, $DisplayName)
        [Console]::Error.WriteLine('update called')
        if ($EntityId -ne $this.ExpectedUuid -or $EntityId -notin @('uuid-eval', 'uuid-vceval', 'uuid-empty', 'uuid-stale')) {
            throw 'Unexpected write target'
        }
        if ($LicenseKey -ne $script:registeredKey) {
            throw 'A specified parameter was not correct: licenseKey'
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
function Get-VM {
    [CmdletBinding()] param($Server)
    if ($Server -ne 'connection') { throw 'Expected an explicit vCenter connection' }
    foreach ($name in 'app[1]', 'app1', 'duplicate', 'duplicate', 'broken', 'already', 'unverified') {
        [PSCustomObject]@{ Name = $name; ExtensionData = @{ MoRef = $name } }
    }
}
$script:parents = @{ already = @{ Value = 'resgroup-v123' } }
function Get-VApp {
    [CmdletBinding()] param($Server)
    if ($Server -ne 'connection') { throw 'Expected an explicit vCenter connection' }
    foreach ($name in 'App[1]', 'App1', 'Nonunique', 'Nonunique') {
        $id = if ($name -eq 'App[1]') { 'resgroup-v123' } else { 'wrong-destination' }
        $view = [PSCustomObject]@{ MoRef = @{ Value = $id } }
        $view | Add-Member -MemberType ScriptMethod -Name MoveIntoResourcePool -Value {
            param([object[]]$List)
            if ($List.Count -ne 1 -or $this.MoRef.Value -ne 'resgroup-v123') {
                throw 'Expected one VM and the literal destination'
            }
            $vmId = $List[0]
            [Console]::Error.WriteLine("move attempted $vmId")
            if ($vmId -eq 'broken') { throw 'Move rejected (secret)' }
            if ($vmId -ne 'unverified') { $script:parents[$vmId] = $this.MoRef }
        }
        [PSCustomObject]@{ Name = $name; ExtensionData = $view }
    }
}
function New-Snapshot {
    [CmdletBinding(SupportsShouldProcess)]
    param($VM, $Server, $Name, [switch]$Memory, [switch]$Quiesce, [switch]$RunAsync)
    if ($Memory -or $Quiesce -or $RunAsync -or $WhatIfPreference -or $ConfirmPreference -ne 'None') {
        throw 'Unexpected snapshot flags'
    }
    if ($Server -ne 'connection' -or $Name -ne 'Before maintenance') {
        throw 'Unexpected snapshot target or name'
    }
    [Console]::Error.WriteLine("attempted $($VM.Name)")
    if ($VM.Name -eq 'broken') { throw 'Snapshot operation rejected' }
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

    def test_snapshot_matches_literal_names_and_reports_partial_failures(self):
        names = ["broken", "app[1]", "duplicate", "missing"]
        result = self.run_powershell(
            SCRIPTS_DIR / "New-VMSnapshots.ps1", "vc",
            vmNames=names, snapshotName="Before maintenance",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual([row["VM"] for row in rows], names)
        self.assertEqual([row["Status"] for row in rows], ["Failed", "Created", "Skipped", "Skipped"])
        self.assertIn("Snapshot operation rejected", rows[0]["Details"])
        self.assertEqual(
            [line for line in result.stderr.splitlines() if line.startswith("attempted ")],
            ["attempted broken", "attempted app[1]"],
        )

    def test_vapp_move_verifies_membership_and_continues_after_failures(self):
        names = ["broken", "app[1]", "duplicate", "missing", "already", "unverified"]
        result = self.run_powershell(VAPP_MOVE_SCRIPT, "vc", vmNames=names, vAppName="app[1]")
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual([row["VM"] for row in rows], names)
        self.assertEqual([row["vApp"] for row in rows], ["App[1]"] * len(names))
        self.assertEqual(
            [row["Status"] for row in rows], ["Failed", "Moved", "Skipped", "Skipped", "Skipped", "Failed"],
        )
        self.assertIn("Move rejected ([redacted])", rows[0]["Details"])
        self.assertIn("already directly in this vApp", rows[4]["Details"])
        self.assertIn("did not confirm membership", rows[5]["Details"])
        self.assertEqual(
            [line for line in result.stderr.splitlines() if line.startswith("move attempted ")],
            ["move attempted broken", "move attempted app[1]", "move attempted unverified"],
        )

    def test_vapp_move_blocks_missing_or_ambiguous_destinations(self):
        for destination, error in (("Unknown", "No vApp found"), ("Nonunique", "More than one vApp")):
            with self.subTest(destination=destination):
                result = self.run_powershell(VAPP_MOVE_SCRIPT, "vc", vmNames=["app[1]"], vAppName=destination)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertNotIn("move attempted", result.stderr)

    def test_assigns_only_to_unlicensed_or_evaluation_vcenter(self):
        for server in ("empty", "eval", "vceval"):
            with self.subTest(server=server):
                result = self.run_powershell(ASSIGN_SCRIPT, server, licenseKey=TEST_KEY, confirmed=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(
                    [line for line in result.stderr.splitlines() if line.endswith(" called")],
                    ["update called"] if server == "eval" else ["add called", "update called"],
                )
                self.assertEqual(json.loads(result.stdout), [{"Status": "License assigned"}])

    def test_rejects_paid_license_unconfirmed_and_multi_target_requests(self):
        for server, confirmed, error in (
            ("vc1", True, "already has a non-evaluation"),
            ("nonzero-eval", True, "already has a non-evaluation"),
            ("unknown-edition", True, "already has a non-evaluation"),
            ("empty", False, "must be explicitly confirmed"),
            ("vc1,vc2", True, "exactly one vCenter"),
        ):
            with self.subTest(server=server, confirmed=confirmed):
                result = self.run_powershell(ASSIGN_SCRIPT, server, licenseKey=TEST_KEY, confirmed=confirmed)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
                self.assertNotIn("add called", result.stderr)
                self.assertNotIn("update called", result.stderr)

    def test_inventory_rejection_is_redacted_and_prevents_assignment(self):
        result = self.run_powershell(ASSIGN_SCRIPT, "rejected", licenseKey=TEST_KEY, confirmed=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("add called", result.stderr)
        self.assertIn("Could not add the license to vCenter inventory", result.stderr)
        self.assertIn("[redacted]", result.stderr)
        self.assertNotIn(TEST_KEY, result.stderr)
        self.assertNotIn("update called", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_esxi_batch_replaces_paid_keys_and_verifies_each_host(self):
        hosts = [f"192.0.2.{i}" for i in range(1, 5)]
        result = self.run_powershell(
            SCRIPTS_DIR / "Set-ESXiHostLicenses.ps1", "", hosts=hosts, licenseKey=TEST_KEY, confirmed=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual([row["Host"] for row in rows], hosts)
        self.assertEqual([row["Status"] for row in rows], ["Assigned", "Failed", "Already assigned", "Failed"])
        self.assertIn("Rejected [redacted] ([redacted])", rows[1]["Details"])
        self.assertIn("did not report the requested key", rows[3]["Details"])
        self.assertNotIn("host update 192.0.2.3", result.stderr)

    def test_esxi_batch_rejects_unconfirmed_or_duplicate_targets_before_connecting(self):
        for hosts, confirmed in ((["192.0.2.1"], False), (["192.0.2.1"] * 2, True)):
            with self.subTest(hosts=hosts, confirmed=confirmed):
                result = self.run_powershell(
                    SCRIPTS_DIR / "Set-ESXiHostLicenses.ps1", "", hosts=hosts, licenseKey=TEST_KEY, confirmed=confirmed,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn("test warning", result.stderr)

    def test_requires_readback_confirmation(self):
        result = self.run_powershell(ASSIGN_SCRIPT, "stale", licenseKey=TEST_KEY, confirmed=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not confirm the requested assignment", result.stderr)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
