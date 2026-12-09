import json
import re
import shutil
import subprocess
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path


SCRIPTS_DIR = Path(__file__).with_name("scripts")
ASSIGN_LICENSE = "Assign vCenter License"
ASSIGN_ESXI_LICENSE = "Assign ESXi Host Licenses"
SNAPSHOT_VMS = "Create VM Snapshots"
MOVE_VMS_TO_VAPP = "Move VMs into a vApp"
UPGRADE_ESXI = "Upgrade ESXi Hosts"
UPGRADE_PROGRESS_PREFIX = "ESXI_PROGRESS: "
SCRIPTS = {
    ASSIGN_LICENSE: ("Set-VCenterLicense.ps1", ("Status",)),
    SNAPSHOT_VMS: ("New-VMSnapshots.ps1", ("VM", "Snapshot", "Status", "Details")),
    MOVE_VMS_TO_VAPP: ("Move-VMsToVApp.ps1", ("VM", "vApp", "Status", "Details")),
    UPGRADE_ESXI: ("Update-ESXiHosts.ps1", ("Host", "Version", "Build", "Rebooted")),
    ASSIGN_ESXI_LICENSE: ("Set-ESXiHostLicenses.ps1", ("Host", "Status", "Details")),
}


@dataclass(frozen=True)
class SnapshotOptions:
    vm_names: list[str]
    snapshot_name: str


@dataclass(frozen=True)
class VAppMoveOptions:
    vm_names: list[str]
    vapp_name: str


@dataclass(frozen=True)
class UpgradeOptions:
    hosts: list[str]
    depot_path: str
    profile: str


class UpgradeFailed(RuntimeError):
    def __init__(self, message: str, completed: list[dict[str, object]]) -> None:
        super().__init__(message)
        self.completed = completed


def _stream_upgrade(
    command: list[str], payload: str, on_progress: Callable[[str], None],
) -> subprocess.CompletedProcess[str]:
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        encoding="utf-8", errors="replace",
    ) as process:
        assert process.stdin is not None and process.stdout is not None and process.stderr is not None
        # Drain stdout concurrently so a large JSON report cannot block the progress stream.
        with ThreadPoolExecutor(max_workers=1) as executor:
            output = executor.submit(process.stdout.read)
            diagnostics = []
            try:
                try:
                    with process.stdin as stdin:
                        stdin.write(payload)
                except BrokenPipeError:
                    # A child that exits before reading stdin can still report its failure.
                    pass
                for line in process.stderr:
                    if line.startswith(UPGRADE_PROGRESS_PREFIX):
                        on_progress(line.removeprefix(UPGRADE_PROGRESS_PREFIX).rstrip("\r\n"))
                    else:
                        diagnostics.append(line)
                return subprocess.CompletedProcess(command, process.wait(), output.result(), "".join(diagnostics))
            finally:
                if process.poll() is None:
                    process.kill()


def run_script(
    selected_script: str,
    server: str,
    username: str,
    password: str,
    *,
    license_key: str = "",
    confirmed: bool = False,
    snapshot: SnapshotOptions | None = None,
    vapp_move: VAppMoveOptions | None = None,
    upgrade: UpgradeOptions | None = None,
    esxi_hosts: list[str] | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, object]], str]:
    if selected_script not in SCRIPTS:
        raise RuntimeError(f"Unknown script: {selected_script}")
    filename, columns = SCRIPTS[selected_script]
    script = SCRIPTS_DIR / filename
    if not script.is_file():
        raise RuntimeError(f"Script file not found: {filename}")

    executable = shutil.which("pwsh") or shutil.which("powershell")
    if not executable:
        raise RuntimeError("PowerShell was not found. Install PowerShell or add it to PATH.")

    request: dict[str, object] = {"server": server, "username": username, "password": password}
    if selected_script in (ASSIGN_LICENSE, ASSIGN_ESXI_LICENSE):
        request.update(licenseKey=license_key, confirmed=confirmed)
    if selected_script == ASSIGN_ESXI_LICENSE:
        if not esxi_hosts or server:
            raise RuntimeError("Provide ESXi host addresses without a vCenter address.")
        del request["server"]
        request["hosts"] = esxi_hosts
    if selected_script == SNAPSHOT_VMS:
        if snapshot is None:
            raise RuntimeError("The VM snapshot options are required.")
        request.update(vmNames=snapshot.vm_names, snapshotName=snapshot.snapshot_name)
    if selected_script == MOVE_VMS_TO_VAPP:
        if vapp_move is None:
            raise RuntimeError("The vApp move options are required.")
        request.update(vmNames=vapp_move.vm_names, vAppName=vapp_move.vapp_name)
    if selected_script == UPGRADE_ESXI:
        if upgrade is None or server:
            raise RuntimeError("Provide upgrade options without a vCenter address.")
        del request["server"]
        request.update(hosts=upgrade.hosts, depotPath=upgrade.depot_path, profile=upgrade.profile, confirmed=confirmed)
    command = [executable, "-NoProfile", "-NonInteractive", "-File", str(script)]
    payload = json.dumps(request)
    try:
        if selected_script == UPGRADE_ESXI and on_progress is not None:
            def show_redacted(line: str) -> None:
                on_progress(line.replace(password, "[redacted]") if password else line)

            result = _stream_upgrade(command, payload, show_redacted)
        else:
            result = subprocess.run(
                command, input=payload, capture_output=True, encoding="utf-8", errors="replace",
                timeout=120 if selected_script == ASSIGN_LICENSE else None, check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("The vCenter request timed out after 120 seconds.") from exc
    except OSError as exc:
        raise RuntimeError(f"Unable to start PowerShell: {exc}") from exc

    detail = result.stderr.strip()
    if selected_script == UPGRADE_ESXI:
        detail = "\n".join(line for line in detail.splitlines() if not line.startswith(UPGRADE_PROGRESS_PREFIX)).strip()
    if selected_script in (ASSIGN_LICENSE, ASSIGN_ESXI_LICENSE) and license_key:
        detail = re.sub(re.escape(license_key), "[redacted]", detail, flags=re.IGNORECASE)
    if password:
        detail = detail.replace(password, "[redacted]")
    failure = f"PowerCLI request failed: {detail or 'unknown error'}"
    if result.returncode and (selected_script != UPGRADE_ESXI or not result.stdout.strip()):
        raise RuntimeError(failure)

    try:
        rows = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        message = "PowerCLI returned invalid JSON."
        raise RuntimeError(f"{failure}\n{message}" if result.returncode else message) from exc
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) or not all(column in row for column in columns)
        for row in rows
    ):
        message = "PowerCLI returned an unexpected result format."
        raise RuntimeError(f"{failure}\n{message}" if result.returncode else message)
    report = [{column: row[column] for column in columns} for row in rows]
    if result.returncode:
        raise UpgradeFailed(failure, report)
    return report, detail
