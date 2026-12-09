# Zerto InfraOps

A local Streamlit interface for assigning vCenter licenses, creating VM
snapshots, and moving VMs into vApps.
It also supports direct ESXi host updates from an offline depot.

## Requirements

- Python 3.10 or later and PowerShell (`pwsh` or Windows PowerShell).
- VMware PowerCLI's `VMware.VimAutomation.Core` module installed for the
  PowerShell executable being used. The application prefers `pwsh` if both
  executables are available.
- Network access to the target vCenter, a trusted certificate, and a user with
  permission to perform the selected operation.

Install PowerCLI if needed in the PowerShell version you will use:

```powershell
Install-Module VMware.PowerCLI -Scope CurrentUser
```

Install and launch the interface from this folder:

```powershell
python -m pip install -r requirements.txt
python -m streamlit run app.py --server.address localhost
```

In the left sidebar, choose **VMware**, then select a script. Workflows target
one vCenter, except **Upgrade ESXi Hosts** and **Assign ESXi Host Licenses**,
which connect directly to ESXi.
The app does not change PowerCLI certificate settings; fix
certificate trust rather than disabling validation. Existing PowerCLI
certificate settings still apply.

The **Hyper-V** environment is a placeholder for future scripts.

To switch between light and dark mode, open the top-right menu and choose
**Dark** or **Light** under **Theme**. On older Streamlit versions, look under
**Settings > Theme**.

Credentials are passed to PowerShell over standard input, not command-line
arguments or files. License keys and connection inputs are sensitive and are
visible to the browser session. Run this only on a trusted machine, keep it
bound to localhost, and do not expose it directly to an untrusted network.

## Assigning a license

Select **Assign vCenter License**, enter one vCenter hostname or IPv4 address
and your credentials, paste the license key into the masked field, and confirm
before selecting **Assign license**. The account needs `Global.Licenses`
in addition to permission to query assignments.

The script checks the target before writing. It accepts an unlicensed vCenter
or a built-in evaluation assignment with edition `eval` or `vcEval` and the
all-zero evaluation key. It blocks commercial and unrecognized assignments
and does not assign licenses to ESXi hosts. Once the target passes this check,
the script adds the key to vCenter's license inventory if needed, assigns it,
and verifies the assignment. Use a key compatible with the target vCenter's
version and with available capacity. The pasted key is passed over standard
input and is not included in the assignment result; the form clears on submission.

Do not run assignment alongside other license changes on the same vCenter:
vSphere exposes separate check and update calls, not an atomic
assign-if-unlicensed operation. If the assignment fails or times out, check
the current assignment in the vSphere Client before retrying. A newly added key
can remain in inventory even if assignment fails.

## Creating VM snapshots

Under **VMware**, select **Create VM Snapshots**. Enter one vCenter, its
credentials, one exact VM inventory name per line, and a snapshot name to use
for every VM. Select **Create snapshots** to run the batch. The account needs
permission to view the VMs and create snapshots (`VirtualMachine.State.CreateSnapshot`).

Snapshots run sequentially with memory capture and guest quiescing both off.
Names match literally, ignoring case. Missing or ambiguous names are skipped;
the results report a status for each VM, and a failed snapshot does not stop
the other targets. Snapshots are not backups and are not deleted by this tool.

## Moving VMs into a vApp

Under **VMware**, select **Move VMs into a vApp**. Enter the vCenter hostname
or IPv4 address, username, password, one VM inventory name per line, and the
exact name of an existing destination vApp. Select **Move VMs** to start.
The account needs inventory visibility and `VApp.AssignVM` on each source VM
and on the destination vApp.

Names match literally, ignoring case. A missing or ambiguous vApp blocks the
entire run. Missing or ambiguous VMs and VMs already directly in the vApp are
skipped. Moves run sequentially, and the script verifies each VM's membership
before reporting it as moved. A failure is reported for that VM without
stopping the rest of the batch.

This changes vApp membership only; it does not explicitly migrate VMs to
another host or datastore or change their power state. The destination vApp's
resource and power settings apply to moved VMs. If a run is interrupted,
check vSphere inventory before retrying.

## Upgrading ESXi hosts directly

Under **VMware**, select **Upgrade ESXi Hosts**. Enter one shared ESXi
username and password, the host IPv4 addresses in upgrade order (one per
line), the datastore ZIP path as seen by each host
(e.g. `/vmfs/volumes/shared/offline-depot.zip`), and the exact image profile
name. The app server needs HTTPS access to each host and must trust its
certificate. No SSH or vCenter credentials are needed.

The script runs the equivalent of
`esxcli software profile update -d <depot> --no-hardware-warning -p <profile>`
on each host. It does not evacuate VMs, change maintenance mode, or touch
licenses. Hardware errors and signature checks still apply. The confirmation
allows ignoring hardware warnings and requesting a forced reboot only when
ESXCLI reports one is required. A reboot may interrupt running VMs.

After a reboot, the script waits for the same host to accept a direct login
and report a newer boot time before continuing. It reports the running
version and build without inferring a target from the profile name. If an
update, reboot, or verification fails, it stops and shows the failed host
and results for completed hosts. Keep the page open to see the live per-host
log: connection, profile update, ESXCLI's returned message, reboot decision,
and reconnect checks. ESXCLI returns its message after the update call, not
as a live percentage or host log feed.

## Assigning ESXi host licenses

Under **VMware**, select **Assign ESXi Host Licenses**. Enter the ESXi IPv4
addresses (one per line), a shared ESXi username and password with licensing
permissions, and a license key valid for all listed hosts. Confirm replacement
of any existing licenses, then select **Assign licenses**. The app connects
directly over HTTPS with the same certificate requirements as host upgrades.
No vCenter login or reboot is needed.

The script skips hosts already using the requested key, verifies the key after
each write, and reports **Assigned**, **Already assigned**, or **Failed** per
host. A host failure does not stop the rest of this licensing batch. If a managed
host rejects direct assignment, check its licensing policy in vCenter.

## Adding scripts

Put trusted `.ps1` files in `scripts` and add a display label, filename, and
result columns to `SCRIPTS` in `license_client.py`. These scripts appear under
**VMware** in the sidebar. Environment groups are defined in
`ENVIRONMENT_SCRIPTS` in `app.py`. Each VMware script receives a JSON object with
`username` and `password` on standard input. vCenter workflows also receive
`server`. Each script must emit a JSON array of
objects on standard output (or `[]` for no results), with diagnostics on
standard error and a nonzero exit code on failure. The app adds a `vCenter`
column to vCenter workflow results. The license assignment script also receives `licenseKey`
and `confirmed`.
The vApp move script also receives `vmNames` and `vAppName`.
The ESXi upgrade script receives `hosts`, `depotPath`, `profile`, and
`confirmed` instead of `server`. It can return completed rows on failure.
