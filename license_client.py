import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


SCRIPTS_DIR = Path(__file__).with_name("scripts")
ASSIGN_LICENSE = "Assign vCenter license"
UPGRADE_ESXI = "Upgrade and license ESXi hosts"
SCRIPTS = {
    "vCenter assigned licenses": (
        "Get-VCenterLicenses.ps1",
        ("Name", "LicenseKey", "Total", "Used", "ExpirationDate"),
    ),
    ASSIGN_LICENSE: ("Set-VCenterLicense.ps1", ("Status",)),
    UPGRADE_ESXI: ("Update-ESXiHosts.ps1", ("Host", "Version", "Build", "Rebooted", "Status")),
}


@dataclass(frozen=True)
class UpgradeOptions:
    hosts: list[str]
    depot_path: str
    profile: str


class UpgradeFailed(RuntimeError):
    def __init__(self, message: str, completed: list[dict[str, object]]) -> None:
        super().__init__(message)
        self.completed = completed


def run_script(
    selected_script: str,
    server: str,
    username: str,
    password: str,
    *,
    license_key: str = "",
    confirmed: bool = False,
    upgrade: UpgradeOptions | None = None,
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
    if selected_script in (ASSIGN_LICENSE, UPGRADE_ESXI):
        request.update(licenseKey=license_key, confirmed=confirmed)
    if selected_script == UPGRADE_ESXI:
        if upgrade is None:
            raise RuntimeError("The ESXi upgrade options are required.")
        request.update(
            hosts=upgrade.hosts,
            depotPath=upgrade.depot_path,
            profile=upgrade.profile,
        )
    try:
        result = subprocess.run(
            [executable, "-NoProfile", "-NonInteractive", "-File", str(script)],
            input=json.dumps(request),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=None if selected_script == UPGRADE_ESXI else 120,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("The vCenter request timed out after 120 seconds.") from exc
    except OSError as exc:
        raise RuntimeError(f"Unable to start PowerShell: {exc}") from exc

    detail = result.stderr.strip()
    if selected_script in (ASSIGN_LICENSE, UPGRADE_ESXI) and license_key:
        detail = re.sub(re.escape(license_key), "[redacted]", detail, flags=re.IGNORECASE)
    if password:
        detail = detail.replace(password, "[redacted]")
    failure = f"PowerCLI request failed: {detail or 'unknown error'}"
    if result.returncode and (selected_script != UPGRADE_ESXI or not result.stdout.strip()):
        raise RuntimeError(failure)

    try:
        rows = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        if result.returncode:
            raise RuntimeError(f"{failure}\nThe partial report was not valid JSON.") from exc
        raise RuntimeError("PowerCLI returned invalid JSON.") from exc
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
