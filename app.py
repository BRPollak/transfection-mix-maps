"""Local Streamlit interface for Google Sheets-backed transfection mix maps."""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

from app_version import VERSION
from core import MixMapError, standardize_plate_csv
from native_dialogs import (FolderPickerError, PlatePickerError, PlatePickerTimeout,
                            choose_output_folder, choose_plate_file, choose_plate_files)
from plate_preview import plate_preview_html
from plate_formats import PLATE_FORMATS, get_plate_format
from sources import (APP_DIR, LOCAL_ZONE, STATE_DIR, authenticate_google, auth_status,
                     load_settings, load_snapshot, private_json, refresh_google,
                     read_plate, save_settings, sheet_id)
from results_ui import saved_count, show_result
from workflow import default_configs, generate_batch

IS_PREVIEW = os.getenv("MIXMAP_PREVIEW") == "1"
APP_ICON = APP_DIR / "assets" / "mix-maps-icon.png"

st.set_page_config(page_title=f"Generate transfection mix maps · v{VERSION}", page_icon=str(APP_ICON), layout="wide",
                   initial_sidebar_state="collapsed")

UI_VERSION = 3
# Increment when parsing, calculations, or workbook output semantics change so
# a live session must regenerate results without migrating saved preferences.
CALCULATION_REVISION = 5
FIELDS = {
    "final_volume_ul": ("Final volume to be delivered to each well (µL)", "Before the well overage factor is applied."),
    "dna_to_reagent_ratio_ul_per_ug": ("Transfectant ratio (µL / µg DNA)", "Transfectant volume per microgram of DNA."),
    "well_overage_factor": ("Well overage factor", "1.3 prepares 30% extra for each well."),
    "bulk_overage_factor": ("Bulk overage factor", "The same additional overage applies to every L2000 bulk transfectant mix."),
}
PREF_KEYS = ["reagent_choice", "output_folder", "sheet_url", "credentials_path"]
PREF_KEYS += [f"{r}_{field}" for r in ("LT1", "L2000") for field in FIELDS]


def show_error(exc, *, no_output=False):
    # Keep the explanation together in one compact box. Escape source text so
    # plasmid names and worksheet names cannot become Markdown formatting.
    def plain(value):
        return re.sub(r"([\\`*_{}\[\]()<>#+.!|~-])", r"\\\1", str(value))

    title = exc.title if isinstance(exc, MixMapError) else str(exc)
    parts = [f"**{plain(title)}**"]
    if isinstance(exc, MixMapError):
        if exc.details:
            parts.append("\n".join(f"- {plain(detail)}" for detail in exc.details))
        if exc.fixes:
            parts.append(" ".join(plain(fix) for fix in exc.fixes))
    if no_output and not getattr(exc, "outputs_created", False):
        parts.append("No output was created.")
    st.error("\n\n".join(parts))


def initialize():
    migrated = False
    if st.session_state.get("ui_version") != UI_VERSION:
        try:
            saved = load_settings()
        except MixMapError as exc:
            saved = {}
            st.session_state["settings_error"] = exc
        if saved.get("settings_version") != UI_VERSION:
            # Replace the former default while preserving customized volumes.
            for values in (saved, st.session_state):
                if values.get("L2000_final_volume_ul") == 1500.0:
                    values["L2000_final_volume_ul"] = 25.0
                if values.get("output_folder") == str(APP_DIR / "generated"):
                    values["output_folder"] = ""
                values.pop("duplicate_policy", None)
            migrated = True
        st.session_state.preferences = saved
        # Invalidate a result left open in an older version of the app.
        for key in ["result", "result_fingerprint", "demo", "source_mode", "local_concentration_path", "plate_upload"]:
            st.session_state.pop(key, None)
        st.session_state.ui_version = UI_VERSION
    saved = st.session_state.preferences
    # Plate type belongs to this session, never the saved preferences.
    if st.session_state.get("plate_type") not in PLATE_FORMATS:
        st.session_state.plate_type = 48
    defaults = {"reagent_choice": "LT1", "output_folder": "", "sheet_url": "",
                "credentials_path": str(STATE_DIR / "auth" / "client_credentials.json")}
    choices = {"reagent_choice": ["LT1", "L2000"]}
    for key, default in defaults.items():
        candidate = st.session_state.get(key, saved.get(key, default))
        if not isinstance(candidate, str) or (key in choices and candidate not in choices[key]):
            candidate = default
        st.session_state[key] = candidate
    for reagent, config in default_configs().items():
        for field in FIELDS:
            key = f"{reagent}_{field}"
            value = st.session_state.get(key, saved.get(key, config[field]))
            if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
                value = config[field]
            st.session_state[key] = float(value)
    if migrated:
        persist()
    # Preserve an already selected plate when this local preview hot-reloads.
    if "plates" not in st.session_state and st.session_state.get("plate_bytes"):
        st.session_state.plates = [{"path": st.session_state.plate_path,
                                    "name": st.session_state.plate_name,
                                    "bytes": st.session_state.plate_bytes}]
    for key in ("plate_path", "plate_name", "plate_bytes"):
        st.session_state.pop(key, None)


def preferences():
    saved = st.session_state.get("preferences", {})
    result = {key: st.session_state.get(key, saved.get(key)) for key in PREF_KEYS}
    result["settings_version"] = UI_VERSION
    st.session_state.preferences = result
    return result


def persist():
    try:
        save_settings(preferences())
        st.session_state.pop("save_error", None)
    except OSError as exc:
        st.session_state.save_error = f"Could not save settings on this Mac: {exc}"


def connection_changed():
    st.session_state.pop("sheet_issue", None)
    st.session_state.pop("result", None)
    persist()


def restore_selected_reagent():
    reagent = st.session_state.reagent_choice
    for field in FIELDS:
        st.session_state[f"{reagent}_{field}"] = float(default_configs()[reagent][field])
    persist()


def google_setup(*, expanded):
    path = Path(st.session_state.credentials_path).expanduser()
    with st.expander("One-time Google setup", expanded=expanded):
        st.markdown("""
Set up the Google connection once. Your sign-in and selected Sheet will be remembered.

1. Open [Google Cloud Console](https://console.cloud.google.com/) and select or create a project.
2. Enable **Google Sheets API** and configure **Google Auth Platform / OAuth consent**.
   If the app is in Testing, add your Google account as a test user.
3. Create an **OAuth client ID → Desktop app** and download its JSON file.
4. Choose that JSON below, save it, then press **Sign in to Google**.
""")
        upload = st.file_uploader("Google desktop client file (.json)", type=["json"], key="oauth_client_upload")
        if upload is not None and st.button("Save Google client file"):
            try:
                payload = json.loads(upload.getvalue())
                installed = payload.get("installed", {})
                if not installed.get("client_id") or not installed.get("client_secret"):
                    raise ValueError("Choose a Desktop app OAuth client JSON downloaded from Google Cloud.")
                if installed.get("auth_uri") != "https://accounts.google.com/o/oauth2/auth" or installed.get("token_uri") != "https://oauth2.googleapis.com/token":
                    raise ValueError("The client file must use Google's authentication and token endpoints.")
                target = STATE_DIR / "auth" / "client_credentials.json"
                private_json(target, payload)
                st.session_state.credentials_path = str(target)
                connection_changed()
                st.success("Google client file saved. You can now sign in.")
            except (ValueError, OSError, AttributeError) as exc:
                st.error(str(exc))
        if path.is_file():
            st.caption(f"Saved Google client file: {path.name}")
        st.caption("This app requests read-only access to Google Sheets. Google may occasionally ask you to sign in again.")


def google_section():
    snapshot = None
    issue = None
    with st.container(border=True):
        st.header("1 · Connect your Google Sheet", anchor="sheet")
        status = auth_status(st.session_state.credentials_path)
        needs_setup = status["state"] == "not_connected" and not status.get("client_key")
        google_setup(expanded=needs_setup)
        # Saving a client file completes setup in this same render.
        if needs_setup:
            status = auth_status(st.session_state.credentials_path)
            needs_setup = status["state"] == "not_connected" and not status.get("client_key")
        auth_ready = status["state"] == "saved"
        auth_left, auth_right = st.columns([3, 1])
        with auth_left:
            if auth_ready:
                st.markdown("**Google sign-in saved**")
                st.caption("This Mac remembers your sign-in and selected Sheet.")
            elif needs_setup:
                st.info(f"{status['message'].rstrip('.')}. Complete One-time Google setup above.")
            else:
                st.info(status["message"])
        with auth_right:
            label = "Confirm Google sign-in" if auth_ready else "Sign in to Google"
            sign_in_clicked = st.button(label, disabled=needs_setup, width="stretch")
            change_account_clicked = (status["state"] in ("saved", "needs_sign_in")
                                      and st.button("Change Google account", width="stretch"))
            if sign_in_clicked or change_account_clicked:
                try:
                    message = ("Choose a Google account in the window that opens…" if change_account_clicked else
                               "Checking Google sign-in. Complete sign-in in the window that opens…")
                    with st.spinner(message):
                        if change_account_clicked:
                            authenticate_google(st.session_state.credentials_path, force=True)
                        else:
                            authenticate_google(st.session_state.credentials_path)
                    if change_account_clicked:
                        # A new auth session invalidates saved Sheet snapshots.
                        # Discard the old account's error and workbook preview too.
                        for key in ("sheet_issue", "result", "result_fingerprint"):
                            st.session_state.pop(key, None)
                    persist()
                    st.rerun()
                except (MixMapError, OSError) as exc:
                    show_error(exc)
        st.text_input("Google Sheet URL or ID", key="sheet_url", on_change=connection_changed,
                      placeholder="Paste the Google Sheet containing your plasmid concentrations")
        st.caption("Concentrations must be in ng/µL. The Sheet needs a plasmid-name column and a concentration column.")
        url = st.session_state.sheet_url.strip()
        sid = None
        if url:
            try:
                sid = sheet_id(url)
                snapshot = load_snapshot(url, st.session_state.credentials_path)
            except (MixMapError, ValueError, OSError) as exc:
                issue = exc
        confirm_col, link_col = st.columns([2, 3])
        with confirm_col:
            if st.button("Confirm Sheet & refresh concentrations", type="primary", disabled=not (auth_ready and sid), width="stretch"):
                try:
                    with st.spinner("Opening the Sheet and loading concentrations…"):
                        snapshot = refresh_google(url, st.session_state.credentials_path)
                    st.session_state.pop("sheet_issue", None)
                    issue = None
                    persist()
                except (MixMapError, ValueError, OSError) as exc:
                    st.session_state.sheet_issue = exc
                    if auth_status(st.session_state.credentials_path)["state"] == "needs_sign_in":
                        st.rerun()
        with link_col:
            if sid:
                st.link_button("Open selected Google Sheet ↗", f"https://docs.google.com/spreadsheets/d/{sid}/edit")
        issue = st.session_state.get("sheet_issue", issue)
        if issue:
            show_error(issue)
        problem = None
        if needs_setup:
            problem = "Finish Google setup"
        elif not auth_ready:
            problem = "Sign in to Google again" if status["state"] == "needs_sign_in" else "Sign in to Google"
        elif not sid:
            problem = "Enter a valid Google Sheet URL or ID"
        elif issue:
            problem = "Retry the Sheet refresh"
        elif not snapshot:
            problem = "Confirm and refresh the Sheet"
        report = snapshot.get("validation", {}) if snapshot else {}
        if snapshot:
            title = snapshot.get("title") or "Selected Google Sheet"
            st.text(f"Selected Sheet: {title}")
            fetched = datetime.fromisoformat(snapshot["fetched_at"])
            stamp = fetched.astimezone(LOCAL_ZONE).strftime("%b %d, %Y at %I:%M %p %Z")
            st.caption(f"Last successful load · {stamp}")
            age = (datetime.now(LOCAL_ZONE) - fetched).total_seconds()
            if not problem and age > 24 * 3600:
                st.warning("Your saved concentrations are more than 24 hours old. Refresh if the Sheet has changed.")
                stale_ok = st.checkbox("Use these saved concentrations for this run", value=False,
                                       key="use_saved_" + hashlib.sha256((sid + snapshot["fetched_at"]).encode()).hexdigest()[:12])
                if not stale_ok:
                    problem = "Refresh the Sheet or confirm use of the saved copy"
            if not problem:
                st.success(f"Sheet loaded · {report.get('valid_row_count', 0)} usable concentration rows")
                st.caption("Generate uses this saved copy. Refresh after changing your Sheet.")
            elif issue or not auth_ready:
                st.caption("This saved copy is available for review only.")
            with st.expander("See saved concentrations"):
                checks = [{"Worksheet": r["title"], "Status": r["status"],
                           "Plasmid column": r.get("plasmid_column") or "—",
                           "Concentration column": r.get("concentration_column") or "—",
                           "Usable rows": r.get("valid_row_count", 0)} for r in report.get("worksheets", [])]
                if checks:
                    st.dataframe(pd.DataFrame(checks), hide_index=True, width="stretch")
                if report.get("preview"):
                    st.dataframe(pd.DataFrame(report["preview"]), hide_index=True, width="stretch")
        if problem and not needs_setup and auth_ready:
            st.caption(f"Next step · {problem}.")
    return snapshot, problem


def read_selection(path):
    path = Path(path)
    if path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError(f"{path.name}: choose a plate CSV smaller than 20 MB.")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"{path.name}: this plate CSV is empty.")
    return {"path": str(path), "name": path.name, "bytes": data}


def update_selection(plates, *, preview=None, new_batch=False):
    """Commit a successful edit and invalidate only the old generated preview."""
    state = st.session_state
    state.plates = plates
    state.pop("result", None)
    state.pop("result_fingerprint", None)
    paths = [p["path"] for p in plates]
    if not paths:
        state.pop("preview_plate", None)
    elif preview or state.get("preview_plate") not in paths:
        state.preview_plate = preview or paths[0]
    # A freshly selected batch always gets the existing destination policy.
    # Editing a row within a batch keeps its explicitly chosen folder.
    if new_batch or (len(paths) == 1 and not state.output_folder):
        state.output_folder = str(Path(paths[0]).parent) if len(paths) == 1 else ""
        persist()


def edit_plate(plates, index):
    plate = plates[index]
    number = index + 1
    with st.container(horizontal=True, gap="small"):
        replace = st.button(f"Replace file {number}", key=f"replace_{index}")
        remove = st.button(f"Remove file {number}", key=f"remove_{index}")
    if remove:
        update_selection(plates[:index] + plates[index + 1:])
        st.rerun()
    if replace:
        try:
            path = choose_plate_file(str(Path(plate["path"]).parent))
            if not path:
                return
            if any(i != index and Path(p["path"]).resolve() == Path(path).resolve()
                   for i, p in enumerate(plates)):
                raise ValueError("That CSV is already in this batch. Choose a different file.")
            changed = plates.copy()
            changed[index] = read_selection(path)
            update_selection(changed, preview=path, new_batch=len(plates) == 1)
            st.rerun()
        except (PlatePickerError, OSError, ValueError) as exc:
            show_error(exc)
            st.caption("The original selection is still in place.")


def plate_section():
    st.header("2 · Plate layout", anchor="layout")
    plate_type = st.selectbox("Plate type", list(PLATE_FORMATS), key="plate_type",
                             format_func=lambda value: get_plate_format(value).label,
                             help="Applies to every selected CSV. Each new app session starts at 48-well.")
    plate_format = get_plate_format(plate_type)
    st.caption(f"Allowed wells: {plate_format.well_range}. Empty template wells outside this range are ignored.")
    if st.button("Choose plate CSVs…", icon="📄"):
        try:
            initial_folder = st.session_state.output_folder or str(Path.home())
            selected = choose_plate_files(initial_folder)
            if selected:
                if len(selected) > 5:
                    raise ValueError("Choose up to 5 plate layouts at once.")
                update_selection([read_selection(p) for p in selected], preview=selected[0], new_batch=True)
        except PlatePickerTimeout as exc:
            st.warning(f"{exc} Your selection and any previews are unchanged.")
        except (PlatePickerError, OSError, ValueError) as exc:
            for key in ("plates", "preview_plate", "result"):
                st.session_state.pop(key, None)
            show_error(exc)

    plates = st.session_state.get("plates", [])
    if not plates:
        st.caption("Choose up to 5 CSVs on your Mac. Use Command-click or Shift-click to select several files.")
    else:
        st.caption("Choosing a new batch replaces the full list. To change one file, use its controls below.")
    st.caption("Wide format: Well, Plasmid1, Mass1 (ng), … · Long format: Well, Plasmid, Mass (ng).")

    paths = [plate["path"] for plate in plates]
    names = [plate["name"] for plate in plates]
    labels = {path: name if names.count(name) == 1 else f"{name} — {Path(path).parent}"
              for name, path in zip(names, paths)}
    previews = {}
    for i, plate in enumerate(plates):
        path = plate["path"]
        with st.container(border=True):
            info, actions = st.columns([3, 2], vertical_alignment="center")
            with info:
                st.text(f"{i + 1}. {plate['name']}")
                st.caption(path)
            with actions:
                edit_plate(plates, i)
            try:
                wells, entries, _ = standardize_plate_csv(read_plate(plate["bytes"]), plate_type=plate_type)
                previews[path] = (wells, entries)
            except (MixMapError, ValueError) as exc:
                details = exc.details if isinstance(exc, MixMapError) else []
                show_error(MixMapError(f"{labels[path]} · {exc}", details=details,
                                       fixes=[f"Check the plate type or use Replace file {i + 1} to reload a corrected CSV."]),
                           no_output=True)

    with st.container(border=True, width=660, key="plate_preview_card"):
        heading, selector = st.columns([1, 1], vertical_alignment="center")
        with heading:
            heading_text = ("Single well (dish) preview" if plate_type == 1 else
                            f"{plate_format.label} plate preview")
            st.markdown(f"**{heading_text}**")
        with selector:
            if len(plates) > 1:
                if st.session_state.get("preview_plate") not in labels:
                    st.session_state.preview_plate = paths[0]
                preview_path = st.selectbox("Plate to preview", paths, format_func=labels.get, key="preview_plate")
            else:
                preview_path = paths[0] if paths else None
        if preview_path and preview_path not in previews:
            st.info("Preview unavailable. See the file error above.")
            st.text(labels[preview_path])
        else:
            wells, entries = previews.get(preview_path, (None, None))
            # The preview uses a fixed script. File contents are escaped as text.
            st.html(plate_preview_html(entries, wells, embedded=True,
                                       reagent=st.session_state.reagent_choice, plate_type=plate_type),
                    unsafe_allow_javascript=True)
    return plates, bool(plates) and len(previews) == len(plates)


@st.dialog("Help & templates", width="medium")
def help_dialog():
    st.write("Download a blank template to edit in your own workspace.")
    for label, name, mime in [
        ("Plate layout (.csv)", "48-well-plate-layout.csv", "text/csv"),
        ("Google Sheets inventory (.xlsx)", "google-sheets-stocks-template.xlsx",
         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ]:
        st.download_button(label, (APP_DIR / "examples" / name).read_bytes(), name, mime,
                           on_click="ignore", width="stretch", icon=":material/download:")
    guide = (APP_DIR / "HELP.md").read_text(encoding="utf-8").split("\n", 1)[1]
    st.markdown(guide.replace("\n## ", "\n### "), anchors=False)


def page_header():
    st.markdown("""<style>
    .block-container {padding-top:3.75rem; padding-bottom:4rem; max-width:1120px;}
    .app-brand {display:flex; align-items:center; gap:1rem;}
    .app-brand img {width:4.25rem; height:4.25rem; flex-shrink:0;}
    .app-brand h1 {padding:0; font-size:clamp(1.5rem,3.4vw,2.25rem); letter-spacing:-.035em;}
    .app-brand .version {color:#195f54; font-weight:600; font-size:.875rem;}
    .block-container h2 {font-size:1.5rem; letter-spacing:-.02em; scroll-margin-top:9rem;}
    .block-container :is(a,button,input,summary,[tabindex]):focus-visible {
        outline:3px solid #064ca3; outline-offset:2px;
    }
    .block-container :focus {scroll-margin-block:9rem 1rem;}
    .block-container div:has(> .st-key-step_navigation) {
        position:sticky; top:0; z-index:20; background:#fafbf8; padding-bottom:1rem;
    }
    .step-links {display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:.5rem;
                 padding:.375rem 0; background:#fafbf8;}
    .step-links a[href] {display:flex; flex-direction:column; padding:.5rem .8rem;
        background:#fff; color:#20352f; text-decoration:none; border:1px solid #b4c6bb;
        border-radius:.65rem; line-height:1.4; overflow-wrap:anywhere;}
    .step-links a[href].ready {background:#e6f2ec; border-color:#9dbfb3;}
    .step-links a[href]:hover {border-color:#195f54; text-decoration:underline;}
    .step-links span {font-size:.84rem; color:#435950;}
    .step-links .ready span {color:#145848;}
    .block-container [data-testid="stCaptionContainer"] {opacity:1; color:#435950; overflow-wrap:anywhere;}
    .block-container [data-testid="stCaptionContainer"] p {color:inherit; font-size:.9rem;}
    .block-container [data-testid="stCaptionContainer"] code {
        color:#21473f; font-size:.875rem; white-space:pre-wrap; overflow-wrap:anywhere;
    }
    div[data-testid="stMetric"] {background:#edf2ed; padding:14px 18px; border-radius:12px;}
    @media(max-width:660px) {
        .step-links {grid-template-columns:1fr 1fr; gap:.35rem;}
        .step-links a[href] {padding:.4rem .6rem;}
        .app-brand img {width:3rem; height:3rem;}
        .block-container div:has(> .st-key-step_navigation) {position:static;}
        .block-container h2, .block-container :focus {scroll-margin-top:4rem;}
    }
    @media(max-height:550px) {.block-container div:has(> .st-key-step_navigation) {position:static;}}
    </style>""", unsafe_allow_html=True)
    icon_data = base64.b64encode(APP_ICON.read_bytes()).decode("ascii")
    edition = "Local preview" if IS_PREVIEW else "Local workspace"
    title, help_button = st.columns([4, 1], vertical_alignment="center")
    with title:
        st.markdown(
            f'<div class="app-brand"><img src="data:image/png;base64,{icon_data}" alt="">'
            f'<div><h1 id="top">Transfection Mix Maps</h1><div class="version">{edition} · v{VERSION}'
            '</div></div></div>', unsafe_allow_html=True)
    if help_button.button("Help & templates", width="stretch"):
        help_dialog()
    if IS_PREVIEW:
        st.caption("This test build keeps Google sign-in and preferences separate from the installed app.")
    with st.container(key="step_navigation"):
        return st.empty()


def step_links(nav, sheet_ready, plates, plate_ready, reagent, result, destination, failed):
    count = len(plates)
    saved = saved_count(result, destination)
    has_error = failed or (result and any(a.get("save_error") for a in result["artifacts"]))
    if has_error:
        save_step = "Review error"
    elif result and (not destination or not destination.is_dir()):
        save_step = "Choose folder"
    elif result:
        save_step = f"{saved} of {count} saved"
    elif sheet_ready and plate_ready:
        save_step = "Generate"
    else:
        save_step = "Waiting"
    steps = [
        ("sheet", "Sheet", "Ready" if sheet_ready else "Action needed", sheet_ready),
        ("layout", "Layout", f"{count} selected" if plate_ready else ("Check files" if plates else "Choose CSVs"), plate_ready),
        ("settings", "Settings", reagent, True),
        ("save", "Save", save_step, bool(count and saved == count and not has_error)),
    ]
    links = ['<nav class="step-links" aria-label="Workflow steps">']
    for i, (anchor, label, detail, complete) in enumerate(steps, 1):
        state = "ready" if complete else "pending"
        mark = "✓ " if complete else ""
        links.append(f'<a href="#{anchor}" target="_self" class="{state}"><strong>{i} · {label}</strong>'
                     f'<span>{mark}{detail}</span></a>')
    nav.markdown("".join(links) + "</nav>", unsafe_allow_html=True, width="stretch")


def main():
    initialize()
    nav = page_header()
    if "settings_error" in st.session_state:
        show_error(st.session_state.pop("settings_error"))
    snapshot, sheet_problem = google_section()
    sheet_ready = sheet_problem is None

    plates, plate_ready = plate_section()
    multiple_plates = len(plates) > 1

    st.header("3 · Reagent settings", anchor="settings")
    st.radio("Transfectant", ["LT1", "L2000"], horizontal=True, key="reagent_choice", on_change=persist)
    reagent = st.session_state.reagent_choice
    visible_fields = list(FIELDS) if reagent == "L2000" else list(FIELDS)[:3]
    columns = st.columns(2)
    for i, field in enumerate(visible_fields):
        label, help_text = FIELDS[field]
        with columns[i % 2]:
            st.number_input(label, min_value=0.001, step=0.1, format="%.3f", key=f"{reagent}_{field}",
                            help=help_text, on_change=persist)
    st.caption("L2000 prepares separate DNA mixtures and up to five bulk transfectant mixes per plate, "
               "one for each distinct positive total DNA mass." if reagent == "L2000" else
               "LT1 prepares one complete mix per well.")
    st.button(f"Restore {reagent} defaults", on_click=restore_selected_reagent)

    st.header("4 · Generate and save", anchor="save")
    folder_col, name_col = st.columns([1, 2])
    with folder_col:
        if st.button("Choose save folder…", icon="📁", width="stretch"):
            try:
                selected = choose_output_folder(st.session_state.output_folder or str(Path.home()))
                if selected:
                    if selected != st.session_state.output_folder:
                        for artifact in st.session_state.get("result", {}).get("artifacts", []):
                            artifact.pop("save_error", None)
                    st.session_state.output_folder = selected
                    persist()
            except FolderPickerError as exc:
                st.error(str(exc))
    with name_col:
        destination = Path(st.session_state.output_folder).expanduser() if st.session_state.output_folder else None
        if destination:
            st.text(f"Selected folder: {destination.name or str(destination)}")
            st.caption(str(destination))
        else:
            st.caption("Choose an output folder for all selected plates." if multiple_plates else
                       "Select a plate CSV or choose an existing folder.")
    st.caption("Generate creates a preview. Save each workbook to the selected folder when you’re ready.")
    if destination and not destination.is_dir():
        st.error("The selected folder is no longer available. Choose an existing folder.")
    if "save_error" in st.session_state:
        st.error(st.session_state.save_error)

    configs = default_configs()
    for r in configs:
        for field in FIELDS:
            configs[r][field] = st.session_state[f"{r}_{field}"]
    preferences()  # Retain hidden reagent settings when Streamlit removes their widgets.
    ready = bool(plate_ready and sheet_ready)
    fingerprint = hashlib.sha256(json.dumps({
        "calculation_revision": CALCULATION_REVISION,
        "plate_type": st.session_state.plate_type,
        "plates": [{"path": p["path"], "name": p["name"], "hash": hashlib.sha256(p["bytes"]).hexdigest()} for p in plates],
        "snapshot": snapshot, "reagent": reagent,
        "config": configs[reagent],
        "sheet_ready": sheet_ready,
    }, sort_keys=True).encode()).hexdigest()
    if st.session_state.get("result") and st.session_state.get("result_fingerprint") != fingerprint:
        st.session_state.pop("result", None)
        st.info("Inputs or calculations changed. Generate again to preview results for these settings.")
    generate_label = (f"Generate {len(plates)} {reagent} Excel mix maps" if multiple_plates else
                      f"Generate {reagent} Excel mix map")
    failed = False
    if st.button(generate_label, type="primary", disabled=not ready, width="stretch"):
        st.session_state.pop("result", None)
        try:
            with st.spinner("Checking all plate inputs and building your workbooks…"):
                result = generate_batch(plates, snapshot["tables"],
                                        f"Google Sheet: {snapshot['sheet_id']}", snapshot["fetched_at"],
                                        [reagent], configs, plate_type=st.session_state.plate_type)
            st.session_state.result = result
            st.session_state.result_fingerprint = fingerprint
            persist()
        except Exception as exc:
            failed = True
            show_error(exc, no_output=True)
    if not ready:
        actions = []
        if sheet_problem:
            actions.append(f"[{sheet_problem}](#sheet)")
        if not plate_ready:
            actions.append("[Check the flagged CSVs](#layout)" if plates else "[Choose plate CSVs](#layout)")
        st.markdown("**Before generating**  " + " · ".join(actions))
    result = st.session_state.get("result")
    if result:
        show_result(result, configs[reagent], destination, show_error)
    step_links(nav, sheet_ready, plates, plate_ready, reagent, result, destination, failed)
    st.divider()
    st.caption("Benjamin Pollak | brpollak@uscd.edu")


main()
