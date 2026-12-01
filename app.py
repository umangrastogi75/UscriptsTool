import streamlit as st

from license_client import ASSIGN_LICENSE, SCRIPTS, UPGRADE_ESXI, UpgradeFailed, UpgradeOptions, run_script


ENVIRONMENT_SCRIPTS = {
    "VMware": tuple(SCRIPTS),
    "Hyper-V": (),
}
SCRIPT_INTROS = {
    "vCenter assigned licenses": ("READ ONLY", "Check which license is assigned to each vCenter Server."),
    ASSIGN_LICENSE: ("LICENSE CHANGE", "Apply a license to an unlicensed or evaluation-mode vCenter."),
    UPGRADE_ESXI: ("MAINTENANCE WORKFLOW", "Upgrade, verify, and license ESXi hosts one at a time."),
}

st.set_page_config(page_title="Infrastructure Scripts", layout="wide", initial_sidebar_state="auto")
st.html("""
<style>
.st-key-ops_header {
    background: var(--st-secondary-background-color, #fff);
    border-radius: 0.85rem;
}
.st-key-ops_header h1 {
    font-size: clamp(1.7rem, 3.8vw, 2.8rem);
    padding-top: 0;
}
[data-testid="stSidebar"] [role="radiogroup"] label {
    border-radius: 0.6rem;
    padding: 0.55rem 0.6rem;
    margin: 0;
}
[data-testid="stSidebar"] [role="radiogroup"] label:hover,
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
    background: var(--st-secondary-background-color, #fff);
}
[data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) p {
    font-weight: 600;
}
</style>
""")
environment = st.session_state.setdefault("active_environment", "VMware")

with st.sidebar:
    st.caption("INFRASTRUCTURE WORKSPACE")
    st.subheader(":material/dns: Ops Console")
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
upgrading = selected_script == UPGRADE_ESXI
if assigning:
    st.warning("This changes one vCenter. Only unlicensed or evaluation-mode vCenters are eligible.")
if upgrading:
    st.warning(
        "This upgrades and may reboot hosts in the listed order. All VMs must already be powered off. "
        "After verification, the app replaces the ESXi license and exits maintenance mode. "
        "vSAN, image-managed, and HA-enabled clusters are not supported by this workflow."
    )

with st.form(selected_script, clear_on_submit=assigning or upgrading):
    st.subheader("Connection")
    if assigning or upgrading:
        server_list = st.text_input("vCenter hostname or IPv4 address")
    else:
        server_list = st.text_area(
            "vCenter servers (one hostname per line)",
            placeholder="vcenter1.example.com\nvcenter2.example.com",
        )
    account, secret = st.columns(2)
    username = account.text_input("Username" if assigning or upgrading else "Username (shared by all vCenters)")
    password = secret.text_input("Password", type="password")
    license_key = ""
    confirmed = False
    upgrade = None
    if upgrading:
        st.divider()
        st.subheader("Upgrade plan")
        host_list = st.text_area("ESXi inventory names (one per line, in upgrade order)")
        depot, profile = st.columns(2)
        upgrade = UpgradeOptions(
            hosts=[line.strip() for line in host_list.splitlines() if line.strip()],
            depot_path=depot.text_input("Depot ZIP path", placeholder="/vmfs/volumes/shared/offline-bundle.zip").strip(),
            profile=profile.text_input("Exact image profile name").strip(),
        )
        license_key = st.text_input("ESXi license key", type="password").strip()
        confirmed = st.checkbox("I approve the listed upgrades, reboots, and replacement of existing ESXi licenses.")
    elif assigning:
        st.divider()
        st.subheader("License")
        license_key = st.text_input("License key", type="password").strip()
        confirmed = st.checkbox("I confirm assignment to this vCenter.")
    submitted = st.form_submit_button(
        "Start ESXi upgrade" if upgrading else "Assign license" if assigning else "Run script",
        type="primary",
    )

if submitted:
    st.session_state.pop("script_result", None)
    servers = list(dict.fromkeys(line.strip() for line in server_list.splitlines() if line.strip()))
    if upgrading and (
        len(servers) != 1 or upgrade is None
        or not all((upgrade.hosts, upgrade.depot_path, upgrade.profile))
        or not license_key or not confirmed
    ):
        st.error("Enter one vCenter, the host list, depot, profile, and key, then confirm.")
    elif assigning and (len(servers) != 1 or not license_key or not confirmed):
        st.error("Enter one vCenter and a license key, then confirm the assignment.")
    elif not servers or not username.strip() or not password:
        st.error("Enter at least one vCenter hostname, a username, and a password.")
    else:
        report = []
        progress = "Upgrading ESXi hosts in order. Keep this page open..." if upgrading else f"Running on {len(servers)} vCenter server(s)..."
        with st.spinner(progress):
            for server in servers:
                try:
                    if upgrading or assigning:
                        rows, warnings = run_script(
                            selected_script, server, username.strip(), password,
                            license_key=license_key, confirmed=confirmed, upgrade=upgrade,
                        )
                    else:
                        rows, warnings = run_script(selected_script, server, username.strip(), password)
                except UpgradeFailed as exc:
                    report.append((server, exc.completed or None, "", str(exc)))
                except RuntimeError as exc:
                    report.append((server, None, "", str(exc)))
                else:
                    report.append((server, rows, warnings, ""))
        st.session_state["script_result"] = selected_script, report

result = st.session_state.get("script_result")
if result is not None and result[0] == selected_script:
    st.subheader("Run results")
    combined_rows = []
    for server, rows, warnings, error in result[1]:
        if error:
            st.error(f"{server}: {error}")
        if warnings:
            st.warning(f"{server}: {warnings}")
        if rows is not None:
            if rows:
                combined_rows.extend({"vCenter": server, **row} for row in rows)
            else:
                st.info(f"{server}: No results returned.")
    if combined_rows:
        st.dataframe(combined_rows, hide_index=True, use_container_width=True)
