# vCenter PowerCLI

A local Streamlit interface for running PowerCLI scripts against multiple
vCenters. **vCenter assigned licenses** shows the name, key, total, used, and
expiration date for licenses assigned to each vCenter Server instance. It
excludes ESXi host licenses and unassigned inventory keys. An empty expiration
date means vCenter did not return an `expirationDate` property; it does not
necessarily mean the license is perpetual.

## Requirements

- Python 3.10 or later and PowerShell (`pwsh` or Windows PowerShell).
- VMware PowerCLI's `VMware.VimAutomation.Core` module installed for the
  PowerShell executable being used. The application prefers `pwsh` if both
  executables are available.
- Network access to vCenter, a trusted vCenter certificate, and a user with
  permission to view licenses.

Install PowerCLI if needed in the PowerShell version you will use:

```powershell
Install-Module VMware.PowerCLI -Scope CurrentUser
```

Install and launch the interface from this folder:

*********** ADD .VENV BEFORE LAUNCHING APP **********

```powershell
python -m pip install -r requirements.txt
python -m streamlit run app.py --server.address localhost
```

In the left sidebar, choose **VMware**, then **vCenter assigned licenses**.
Enter one vCenter hostname per line and a username and password shared by all
of them, then select **Run script**. The app runs the
script once per vCenter, disconnects afterward, and labels each row with its
source vCenter. If one server fails, the others are still queried.
The app does not change PowerCLI certificate settings; fix
certificate trust rather than disabling validation. Existing PowerCLI
certificate settings still apply.

The **Hyper-V** environment is a placeholder for future scripts.

Credentials are passed to PowerShell over standard input, not command-line
arguments or files. License keys and connection inputs are sensitive and are
visible to the browser session. Run this only on a trusted machine, keep it
bound to localhost, and do not expose it directly to an untrusted network.

## Assigning a license

Select **Assign vCenter license**, enter one vCenter hostname or IPv4 address
and your credentials, paste the license key into the masked field, and confirm
before selecting **Assign license**. The account needs `Global.Licenses`
in addition to permission to query assignments.

The script checks the target before writing. It accepts an unlicensed vCenter
or a recognized built-in evaluation license, and blocks commercial or
unrecognized assignments. It does not assign licenses to ESXi hosts. The
pasted key is passed over standard input and is not included in the assignment
result; the form clears on submission.

Do not run assignment alongside other license changes on the same vCenter:
vSphere exposes separate check and update calls, not an atomic
assign-if-unlicensed operation. If the assignment fails or times out, check
the current assignment with **vCenter assigned licenses** before retrying.

## Upgrading and licensing ESXi hosts

Select **Upgrade and license ESXi hosts**. Enter one vCenter, its credentials,
the exact ESXi inventory names in upgrade order (one per line), the absolute
depot ZIP path as seen by each host (for example
`/vmfs/volumes/shared/offline-bundle.zip`), the exact image profile, and the
ESXi license key. The
confirmation authorizes host reboots and replacement of existing ESXi
licenses, including paid licenses.

- Use a maintenance window, verified host backups, and a supported,
  hardware-compatible offline bundle. Make sure the key is valid for the
  target release and has sufficient capacity. Use a vCenter account with
  permission to read the host and VM inventory, enter and exit maintenance
  mode, update and reboot hosts, and manage licenses (`Global.Licenses`).
- This offline ESXCLI workflow does not support vSAN, image-managed, or
  HA-enabled clusters. It requires an ESXi release supporting
  `software profile update --dry-run`. Use Lifecycle Manager or a
  cluster-specific remediation procedure where appropriate.
- Power off or evacuate workloads before starting and prevent new workload
  placement for the duration. The script does not invoke VM migration or
  shutdown. It checks all hosts and runs an ESXCLI dry run before making any
  changes; the actual update does not bypass signature or hardware checks.
  It reads the target version and build from the profile's `esx-base` VIB
  and stops during preflight if that information is missing or inconsistent
  across hosts.
- It enters maintenance mode, updates the host, reboots only if ESXCLI
  requires it, and waits for vCenter to report the host connected with the
  depot version and build. After a reboot, it also checks for a newer boot
  time. It assigns and verifies the license, then exits maintenance mode even
  if the host started there. Only then does it move to the next host.
- Keep the page open and do not run overlapping maintenance or upgrade jobs.
  The report appears when the batch completes or stops. A failure stops the
  batch, preserves completed rows, and names the failed stage; it does not
  roll back changes or automatically exit maintenance mode. Inspect the host
  and any running task in vCenter before retrying. The app does not force-kill
  the batch after the two-minute timeout used for the shorter license scripts.

## Adding scripts

Put trusted `.ps1` files in `scripts` and add a display label, filename, and
result columns to `SCRIPTS` in `license_client.py`. These scripts appear under
**VMware** in the sidebar. Environment groups are defined in
`ENVIRONMENT_SCRIPTS` in `app.py`. Each VMware script receives a JSON object with `server`,
`username`, and `password` on standard input. It must emit a JSON array of
objects on standard output (or `[]` for no results), with diagnostics on
standard error and a nonzero exit code on failure. The app adds the `vCenter`
column itself. The assignment and upgrade scripts also receive `licenseKey`
and `confirmed`. The upgrade script additionally receives `hosts`,
`depotPath` and `profile`, and may emit
completed rows alongside a nonzero exit code.
