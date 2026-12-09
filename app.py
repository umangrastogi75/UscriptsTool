import streamlit as st

from license_client import (
    ASSIGN_ESXI_LICENSE, ASSIGN_LICENSE, MOVE_VMS_TO_VAPP, SCRIPTS, SNAPSHOT_VMS,
    UPGRADE_ESXI, SnapshotOptions, UpgradeFailed, UpgradeOptions, VAppMoveOptions, run_script,
)


ENVIRONMENT_SCRIPTS = {
    "VMware": tuple(SCRIPTS),
    "Hyper-V": (),
}
SCRIPT_INTROS = {
    ASSIGN_ESXI_LICENSE: ("LICENSE CHANGE", "Assign one license key directly to multiple ESXi hosts."),
    ASSIGN_LICENSE: ("LICENSE CHANGE", "Apply a license to an unlicensed or evaluation-mode vCenter."),
    SNAPSHOT_VMS: ("VM CHANGE", "Create disk snapshots without capturing memory or quiescing the guest."),
    MOVE_VMS_TO_VAPP: ("VM CHANGE", "Move existing VMs into an existing vApp on the selected vCenter."),
    UPGRADE_ESXI: ("HOST CHANGE", "Apply an offline ESXi image profile to each host in order, without vCenter."),
}

st.set_page_config(page_title="Zerto InfraOps", layout="wide", initial_sidebar_state="auto")
st.html("""
<style>
.st-key-ops_header {
    background: color-mix(in srgb, currentColor 5%, transparent);
    border-radius: 0.85rem;
}
.st-key-ops_header h1 {
    font-size: clamp(1.36rem, 3.04vw, 2.24rem);
    padding-top: 0;
}
[data-testid="stSidebar"] [role="radiogroup"] label {
    border-radius: 0.6rem;
    padding: 0.55rem 0.6rem;
    margin: 0;
}
[data-testid="stSidebar"] [role="radiogroup"] label:hover,
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
    background: color-mix(in srgb, currentColor 8%, transparent);
}
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) p {
    font-weight: 600;
}
</style>
""")
environment = st.session_state.setdefault("active_environment", "VMware")

with st.sidebar:
    st.caption("INFRASTRUCTURE WORKSPACE")
    st.subheader(":material/dns: Zerto InfraOps")
    st.markdown("**Environments**")
    for column, name in zip(st.columns(len(ENVIRONMENT_SCRIPTS)), ENVIRONMENT_SCRIPTS):
        with column:
            st.button(
                name,
                key=f"environment_{name}",
                type="primary" if name == environment else "secondary",
                on_click=st.session_state.update,
                kwargs={"active_environment": name},
            )
    st.divider()
    scripts = ENVIRONMENT_SCRIPTS[environment]
    if scripts:
        selected_script = st.radio("Scripts", scripts, key=f"scripts_{environment}")
    else:
        selected_script = None
        st.caption("No scripts available.")

if selected_script is None:
    with st.container(border=True, key="ops_header"):
        st.caption("COMING SOON")
        st.title(environment)
        st.write(f"No {environment} scripts have been added yet.")
    st.stop()

kind, intro = SCRIPT_INTROS.get(selected_script, ("SCRIPT", "Configure and run this script."))
with st.container(border=True, key="ops_header"):
    st.caption(f"{environment.upper()} / {kind}")
    st.title(selected_script)
    st.write(intro)

assigning = selected_script == ASSIGN_LICENSE
snapshotting = selected_script == SNAPSHOT_VMS
moving_to_vapp = selected_script == MOVE_VMS_TO_VAPP
upgrading = selected_script == UPGRADE_ESXI
licensing_hosts = selected_script == ASSIGN_ESXI_LICENSE
direct_esxi = upgrading or licensing_hosts
if assigning:
    st.warning("This changes one vCenter. Only unlicensed or evaluation-mode vCenters are eligible.")
if licensing_hosts:
    st.warning("This can replace existing paid licenses. Use one ESXi account and a key valid for all listed hosts.")
if moving_to_vapp:
    st.warning("Moved VMs become subject to the destination vApp's resource and power settings.")
if upgrading:
    st.warning(
        "The update ignores ESXCLI hardware warnings and does not enter maintenance mode or evacuate VMs. "
        "A required reboot can interrupt running workloads. Please use this script in lab environments only."
    )

with st.form(selected_script, clear_on_submit=True):
    st.subheader("Connection")
    server = "" if direct_esxi else st.text_input("vCenter hostname or IPv4 address").strip()
    account, secret = st.columns(2)
    username = account.text_input("ESXi username" if direct_esxi else "Username").strip()
    password = secret.text_input("ESXi password" if direct_esxi else "Password", type="password")
    license_key = ""
    confirmed = False
    snapshot = None
    vapp_move = None
    upgrade = None
    esxi_hosts = None
    if upgrading:
        st.divider()
        st.subheader("Upgrade targets")
        host_list = st.text_area("ESXi IPv4 addresses (one per line, in upgrade order)")
        upgrade = UpgradeOptions(
            hosts=[line.strip() for line in host_list.splitlines() if line.strip()],
            depot_path=st.text_input("Depot ZIP path", placeholder="/vmfs/volumes/datastore/offline-depot.zip").strip(),
            profile=st.text_input("Exact image profile name").strip(),
        )
        confirmed = st.checkbox("I approve ignoring hardware warnings and allowing forced reboots when required.")
    elif licensing_hosts:
        st.divider()
        st.subheader("License targets")
        host_list = st.text_area("ESXi IPv4 addresses (one per line)")
        esxi_hosts = [line.strip() for line in host_list.splitlines() if line.strip()]
        license_key = st.text_input("ESXi license key", type="password").strip()
        confirmed = st.checkbox("I confirm assigning this key and replacing any existing licenses on the listed ESXi hosts.")
    elif assigning:
        st.divider()
        st.subheader("License")
        license_key = st.text_input("License key", type="password").strip()
        confirmed = st.checkbox("I confirm adding the key to inventory if needed and assigning it to this vCenter.")
    elif snapshotting:
        st.divider()
        st.subheader("Snapshot targets")
        vm_list = st.text_area("Exact VM inventory names (one per line)")
        snapshot = SnapshotOptions(
            vm_names=[line.strip() for line in vm_list.splitlines() if line.strip()],
            snapshot_name=st.text_input("Snapshot name").strip(),
        )
    elif moving_to_vapp:
        st.divider()
        st.subheader("VMs and destination")
        vm_list = st.text_area("Exact VM inventory names (one per line)")
        vapp_move = VAppMoveOptions(
            vm_names=[line.strip() for line in vm_list.splitlines() if line.strip()],
            vapp_name=st.text_input("Exact destination vApp name").strip(),
        )
    submitted = st.form_submit_button(
        "Start ESXi upgrade" if upgrading else "Assign licenses" if licensing_hosts else "Assign license" if assigning else
        "Create snapshots" if snapshotting else "Move VMs" if moving_to_vapp else "Run script",
        type="primary",
    )

if submitted:
    st.session_state.pop("script_result", None)
    st.session_state.pop("upgrade_log", None)
    if upgrading and (upgrade is None or not all((upgrade.hosts, upgrade.depot_path, upgrade.profile)) or not confirmed):
        st.error("Enter the host IPs, depot ZIP path, and profile, then confirm the upgrade and reboots.")
    elif assigning and (not server or not license_key or not confirmed):
        st.error("Enter one vCenter and a license key, then confirm the assignment.")
    elif licensing_hosts and (not esxi_hosts or not license_key or not confirmed):
        st.error("Enter the ESXi host IPs and license key, then confirm the assignment and replacement.")
    elif snapshotting and (not server or snapshot is None or not snapshot.vm_names or not snapshot.snapshot_name):
        st.error("Enter one vCenter, at least one VM name, and a snapshot name.")
    elif moving_to_vapp and (not server or vapp_move is None or not vapp_move.vm_names or not vapp_move.vapp_name):
        st.error("Enter one vCenter, at least one VM name, and a destination vApp name.")
    elif not username or not password or (not direct_esxi and not server):
        st.error("Enter an ESXi username and password." if direct_esxi else "Enter a vCenter hostname, a username, and a password.")
    else:
        steps: list[str] = []
        status = st.status("Upgrading ESXi hosts. Keep this page open.", expanded=True) if upgrading else None

        def log_step(message: str) -> None:
            steps.append(message)
            if status is not None:
                status.text(message)

        with st.spinner("Running script...", show_time=True):
            try:
                rows, warnings = run_script(
                    selected_script, server, username, password,
                    license_key=license_key, confirmed=confirmed, snapshot=snapshot, vapp_move=vapp_move, upgrade=upgrade,
                    on_progress=log_step if upgrading else None,
                    esxi_hosts=esxi_hosts,
                )
            except UpgradeFailed as exc:
                report = (server, exc.completed or None, "", str(exc))
            except RuntimeError as exc:
                report = (server, None, "", str(exc))
            else:
                report = (server, rows, warnings, "")
        st.session_state["script_result"] = selected_script, report
        if status is not None:
            failed = bool(report[3])
            status.update(label="ESXi upgrade stopped" if failed else "ESXi upgrade complete",
                          state="error" if failed else "complete")
            st.session_state["upgrade_log"] = steps

result = st.session_state.get("script_result")
if result is not None and result[0] == selected_script:
    if upgrading and not submitted and (saved_steps := st.session_state.get("upgrade_log")):
        with st.expander("ESXi upgrade log"):
            st.text("\n".join(saved_steps))
    st.subheader("Run results")
    server, rows, warnings, error = result[1]
    source = server or "Direct ESXi"
    if error:
        st.error(f"{source}: {error}")
    if warnings:
        st.warning(f"{source}: {warnings}")
    if rows:
        if licensing_hosts and any(row["Status"] == "Failed" for row in rows):
            st.warning("Some hosts could not be licensed. Check the per-host results below.")
        st.dataframe([{"vCenter": server, **row} for row in rows] if server else rows,
                     hide_index=True, use_container_width=True)
    elif rows is not None:
        st.info(f"{source}: No results returned.")
