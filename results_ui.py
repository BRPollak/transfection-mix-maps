"""Display generated workbook previews and explicit, per-file save actions."""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import streamlit as st

import workflow
from plate_formats import get_plate_format


def _literal(text):
    """Keep file and folder names literal in Streamlit's Markdown labels."""
    return re.sub(r"([\\`*_\[\]<>~|$])", r"\\\1", str(text))


def _path_caption(label, path):
    # Long paths should be selectable, including spaces and Markdown punctuation.
    fence = "`" * (1 + max((len(s) for s in re.findall(r"`+", path)), default=0))
    st.caption(f"{label} {fence} {path} {fence}")


def _saved_here(artifact, folder):
    if folder is None:
        return None
    return artifact.get("saves_by_folder", {}).get(folder)


def saved_count(result, destination):
    """Number of workbooks saved at least once to this folder for the current result."""
    if not result or not destination or not destination.is_dir():
        return 0
    folder = destination.resolve()
    return sum(bool(_saved_here(artifact, folder)) for artifact in result["artifacts"])


def _save_key(artifact):
    return "download_" + artifact["name"]


def _save_requested(artifacts, destination):
    # Read each button's single-run trigger before drawing the progress and labels.
    # This runs only after the app has checked that the result is still current.
    for artifact in artifacts:
        if not st.session_state.get(_save_key(artifact)):
            continue
        artifact.pop("save_error", None)
        try:
            saved = workflow.save_artifact(artifact, destination)
        except Exception as exc:
            artifact["save_error"] = exc
        else:
            artifact["saved"] = saved
            artifact.setdefault("saves_by_folder", {})[Path(saved["path"]).parent] = saved


def _save_row(artifact, label, folder, show_error):
    saved = _saved_here(artifact, folder)
    error = artifact.get("save_error")
    if error:
        action = "Retry save for"
        status = "Save failed"
    elif saved:
        action = "Save another copy for"
        status = "Saved"
    else:
        action = "Save workbook for"
        status = "Unsaved"

    with st.container(border=True):
        info, control = st.columns([3, 2], vertical_alignment="center")
        with info:
            st.markdown(f"**{label}** · {status}")
            if saved:
                _path_caption("Saved to", saved["path"])
            else:
                _path_caption("Workbook", artifact["name"])
                if artifact.get("saved"):
                    _path_caption("Last saved to", artifact["saved"]["path"])
        with control:
            st.button(f"{action} {label}", key=_save_key(artifact),
                      disabled=folder is None, width="stretch")
        if error:
            show_error(error)
            for warning in getattr(error, "cleanup_warnings", []):
                st.warning(warning)
        if artifact.get("saved"):
            for warning in artifact["saved"]["warnings"]:
                st.warning(warning)


def _preview(artifact, config):
    plate_format = get_plate_format(artifact["plate_type"])
    if artifact.get("plate_path"):
        _path_caption("Plate layout", artifact["plate_path"])
    _path_caption("Workbook", artifact["name"])
    st.markdown("#### Volumes by well")
    summary = artifact["summary"]
    prepared_volume = config["final_volume_ul"] * config["well_overage_factor"]
    st.caption(f"Prepare {prepared_volume:.3f} µL per DNA-containing well, including well overage. "
               f"Deliver {config['final_volume_ul']:.3f} µL of the completed mixture to each destination well.")
    volume_columns = ["Well", "Total DNA_ng", "Total working DNA_uL", "DNA diluent_uL"]
    if artifact["bulk"]:
        volume_columns += ["Bulk transfectant mix", "Transfection mix target_uL"]
    else:
        volume_columns += ["Reagent_uL"]
    st.dataframe(summary[volume_columns].rename(columns={
        "Total DNA_ng": "DNA to deliver (ng)",
        "Total working DNA_uL": "DNA stock volume to prepare (µL)",
        "DNA diluent_uL": "DNA diluent to prepare (µL)",
        "Transfection mix target_uL": "Bulk aliquot to add (µL)",
        "Reagent_uL": "LT1 to prepare (µL)",
    }), hide_index=True, width="stretch")
    st.markdown("#### Plate map")
    st.dataframe(summary.pivot(index="Row", columns="Col", values="Mix").reindex(
        index=plate_format.rows, columns=plate_format.columns).fillna(""), width="stretch")
    if artifact["bulk"]:
        mixes = artifact["bulk"]["mixes"]
        st.markdown("#### Bulk transfectant mixes")
        st.caption("Prepare each recipe in its own labeled tube. Add the listed aliquot only to the DNA "
                   "mixtures for its assigned wells, then deliver the final volume shown above. "
                   f"Every recipe includes the same {config['well_overage_factor']:g}× well overage "
                   f"and {config['bulk_overage_factor']:g}× bulk overage.")
        recipes = pd.DataFrame([{
            "Mix": mix["Mix"],
            "DNA to deliver per well (ng)": mix["Total DNA_ng"],
            "Assigned wells": ", ".join(mix["Wells"]),
            "L2000 to prepare (µL)": mix["Bulk reagent_uL"],
            "Diluent to prepare (µL)": mix["Bulk diluent_uL"],
            "Total to prepare (µL)": mix["Bulk total_uL"],
            "Aliquot per DNA mixture (µL)": mix["Per-well transfection mix_uL"],
        } for mix in mixes])
        st.dataframe(recipes, hide_index=True, width="stretch")
        st.markdown("#### Bulk mix assignments by well")
        st.dataframe(summary.pivot(index="Row", columns="Col", values="Bulk transfectant mix").reindex(
            index=plate_format.rows, columns=plate_format.columns).fillna(""), width="stretch")


def show_result(result, config, destination, show_error):
    artifacts = result["artifacts"]
    count = len(artifacts)
    folder = destination.resolve() if destination and destination.is_dir() else None
    if folder is not None:
        _save_requested(artifacts, destination)
    saved = saved_count(result, destination)
    noun = "workbook" if count == 1 else "workbooks"
    message = f"{count} {artifacts[0]['reagent']} {noun} generated in {result['elapsed']:.2f} seconds."
    if saved == count and not any(a.get("save_error") for a in artifacts):
        message += " Workbook saved." if count == 1 else " All workbooks saved."
    st.success(message)
    a, b, c = st.columns(3)
    a.metric("Wells", result["wells"])
    b.metric("Plasmid entries", result["entries"])
    c.metric("Unique plasmids", result["plasmids"])
    if result["warnings"]:
        with st.expander(f"Review {len(result['warnings'])} warning(s)", expanded=True):
            for warning in result["warnings"]:
                st.warning(warning)

    st.subheader("Save workbook" if count == 1 else "Save workbooks")
    if folder is None:
        st.info("Choose an existing folder above to enable saving. Previews are available below.")
    else:
        st.progress(saved / count, text=f"{saved} of {count} saved to {_literal(folder.name or folder)}")

    names = [artifact["plate_name"] for artifact in artifacts]
    labels = []
    for index, artifact in enumerate(artifacts, 1):
        name = artifact["plate_name"]
        label = _literal(name)
        if names.count(name) > 1:
            parent = Path(artifact.get("plate_path") or name).parent.name
            source = f", {_literal(parent)}" if parent else ""
            label += f" (plate {index}{source})"
        labels.append(label)
        _save_row(artifact, label, folder, show_error)

    st.subheader("Preview" if count == 1 else "Previews")
    for label, artifact in zip(labels, artifacts):
        title = "Volumes and plate map" if count == 1 else label
        with st.expander(title, expanded=count == 1):
            _preview(artifact, config)
