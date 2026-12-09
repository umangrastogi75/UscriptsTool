import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from license_client import SCRIPTS_DIR, UPGRADE_ESXI, UpgradeFailed, UpgradeOptions, _stream_upgrade, run_script


OPTIONS = UpgradeOptions(
    ["192.0.2.1", "192.0.2.2", "192.0.2.3"], "/vmfs/volumes/shared/offline.zip", "Example-Profile",
)
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")


class UpgradeRunnerTests(unittest.TestCase):
    @patch("license_client.shutil.which", return_value="powershell")
    def test_progress_is_redacted_and_delivered_before_exit(self, which):
        child = """
import json, pathlib, sys, time
request = json.load(sys.stdin)
print("ESXI_PROGRESS: 192.0.2.1: " + request["password"], file=sys.stderr, flush=True)
marker = pathlib.Path(sys.argv[1])
deadline = time.monotonic() + 5
while not marker.exists() and time.monotonic() < deadline:
    time.sleep(0.01)
if not marker.exists():
    sys.exit("Progress was not received in time")
print("192.0.2.1: update failed", file=sys.stderr)
print("[]")
sys.exit(1)
"""
        with tempfile.TemporaryDirectory() as temp:
            marker = Path(temp) / "progress-received"
            messages = []

            def receive(message):
                messages.append(message)
                marker.touch()

            def run_child(command, payload, on_progress):
                return _stream_upgrade([sys.executable, "-c", child, str(marker)], payload, on_progress)

            with patch("license_client._stream_upgrade", side_effect=run_child):
                with self.assertRaisesRegex(UpgradeFailed, r"192\.0\.2\.1: update failed") as error:
                    run_script(UPGRADE_ESXI, "", "root", "secret", upgrade=OPTIONS,
                               confirmed=True, on_progress=receive)
        self.assertEqual(messages, ["192.0.2.1: [redacted]"])
        self.assertNotIn("ESXI_PROGRESS:", str(error.exception))

    @patch("license_client.subprocess.run")
    @patch("license_client.shutil.which", return_value="powershell")
    def test_partial_report_and_direct_request(self, which, run):
        row = {"Host": OPTIONS.hosts[0], "Version": "8.0.3", "Build": "25205845", "Rebooted": True}
        run.return_value = subprocess.CompletedProcess([], 1, json.dumps([row]), "192.0.2.2: failed secret")
        with self.assertRaisesRegex(UpgradeFailed, r"192\.0\.2\.2: failed \[redacted\]") as error:
            run_script(UPGRADE_ESXI, "", "root", "secret", upgrade=OPTIONS, confirmed=True)
        self.assertEqual(error.exception.completed, [row])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {
            "username": "root", "password": "secret", "hosts": OPTIONS.hosts, "depotPath": OPTIONS.depot_path,
            "profile": OPTIONS.profile, "confirmed": True,
        })


@unittest.skipUnless(POWERSHELL, "PowerShell required")
class DirectUpgradeTests(unittest.TestCase):
    def run_upgrade(self, *, fail_second=False, confirmed=True):
        module = r"""
$script:boot = @{}
$script:pending = $false
function Log($Message) { Add-Content -LiteralPath $env:ESXI_LOG -Value $Message }
function Connect-VIServer {
    [CmdletBinding()] param($Server, $Credential, [switch]$NotDefault)
    if ($Credential.UserName -ne 'root' -or $Credential.GetNetworkCredential().Password -ne 'secret' -or -not $NotDefault) {
        throw 'Unexpected connection options'
    }
    Log "$Server connect"
    $Server
}
function Disconnect-VIServer { [CmdletBinding(SupportsShouldProcess)] param($Server) }
function Get-VMHost {
    [CmdletBinding()] param($Server)
    @{ ExtensionData = @{ MoRef = $Server } }
}
function Get-View {
    [CmdletBinding()] param($Id, $Server, $Property)
    if ($Id -eq 'ServiceInstance') { return @{ Content = @{ About = @{ ApiType = 'HostAgent' } } } }
    if ($Id -ne $Server) { throw 'Unexpected host ID' }
    $boot = if ($script:boot[$Server]) { [datetime]'2026-02-01' } else { [datetime]'2026-01-01' }
    Log "$Server boot $($boot.Month)"
    $view = [PSCustomObject]@{
        Address = $Server; Runtime = @{ ConnectionState = 'connected'; BootTime = $boot }
        Summary = @{ Hardware = @{ Uuid = $Server } }
        Config = @{ Product = @{ Version = '8.0.3'; Build = '25205845' } }
    }
    $view | Add-Member ScriptMethod RebootHost_Task {
        param($Force)
        if (-not $Force) { throw 'Expected reboot without maintenance mode' }
        Log "$($this.Address) reboot"
        $script:pending = $true
        'reboot-task'
    }
    $view
}
function Start-Sleep {
    [CmdletBinding()] param($Seconds)
    if ($script:pending) {
        $script:boot['192.0.2.1'] = $true
        $script:pending = $false
    }
}
function Get-EsxCli {
    [CmdletBinding()] param($VMHost, $Server, [switch]$V2)
    $update = [PSCustomObject]@{ Address = $Server }
    $update | Add-Member ScriptMethod Invoke {
        param($Arguments)
        if ($Arguments.Count -ne 3 -or $Arguments.depot[0] -ne '/vmfs/volumes/shared/offline.zip' -or
            $Arguments.profile -ne 'Example-Profile' -or $Arguments.nohardwarewarning -ne $true) {
            throw 'Unexpected ESXCLI arguments'
        }
        Log "$($this.Address) update"
        if ($this.Address -eq '192.0.2.2' -and $env:ESXI_FAIL -eq 'yes') { throw 'Profile rejected' }
        @{ RebootRequired = ($this.Address -eq '192.0.2.1'); Message = "Profile applied.`nUpdate finished." }
    }
    @{ software = @{ profile = @{ update = $update } } }
}
"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module_dir = root / "VMware.VimAutomation.Core"
            module_dir.mkdir()
            (module_dir / "VMware.VimAutomation.Core.psm1").write_text(module, encoding="utf-8")
            log = root / "events.txt"
            env = dict(os.environ, ESXI_LOG=str(log), ESXI_FAIL="yes" if fail_second else "no")
            env["PSModulePath"] = temp + os.pathsep + env.get("PSModulePath", "")
            result = subprocess.run(
                [POWERSHELL, "-NoProfile", "-NonInteractive", "-File", str(SCRIPTS_DIR / "Update-ESXiHosts.ps1")],
                input=json.dumps({
                    "hosts": OPTIONS.hosts, "depotPath": OPTIONS.depot_path, "profile": OPTIONS.profile,
                    "username": "root", "password": "secret", "confirmed": confirmed,
                }),
                capture_output=True, encoding="utf-8", env=env, timeout=30,
            )
            return result, log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def test_waits_for_new_boot_before_connecting_to_next_host(self):
        result, events = self.run_upgrade()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([(row["Host"], row["Rebooted"]) for row in json.loads(result.stdout)],
                         list(zip(OPTIONS.hosts, (True, False, False))))
        start = events.index("192.0.2.1 reboot")
        end = events.index("192.0.2.2 connect")
        self.assertEqual(events[start + 1:end], [
            "192.0.2.1 connect", "192.0.2.1 boot 1", "192.0.2.1 connect", "192.0.2.1 boot 2",
        ])

    def test_profile_failure_reports_host_and_stops_batch(self):
        result, events = self.run_upgrade(fail_second=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("192.0.2.2: failed while applying", result.stderr)
        self.assertIn("ESXI_PROGRESS: 192.0.2.1: Reboot verification Pending", result.stderr.splitlines())
        self.assertIn("ESXI_PROGRESS: 192.0.2.1: Update finished.", result.stderr)
        self.assertIn("ESXI_PROGRESS: 192.0.2.2: Failed while applying", result.stderr)
        self.assertNotIn("ESXI_PROGRESS: 192.0.2.3:", result.stderr)
        self.assertNotIn("192.0.2.3 connect", events)
        self.assertEqual([row["Host"] for row in json.loads(result.stdout)], [OPTIONS.hosts[0]])

    def test_requires_confirmation_before_connecting(self):
        result, events = self.run_upgrade(confirmed=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Confirm the updates and potential forced reboots", result.stderr)
        self.assertEqual(events, [])
