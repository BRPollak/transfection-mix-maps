"""A safe, self-contained plate view for Streamlit's ``st.html``."""
from __future__ import annotations

from html import escape
import math

import pandas as pd

from core import group_dna_masses, parse_well
from plate_formats import get_plate_format


_STYLE = """<style>
.tmm-plate-preview {
  width:100%; min-width:0; max-width:660px; box-sizing:border-box;
  margin:12px 0 24px; padding:20px 22px 18px;
  border:1px solid #d8e1dc; border-radius:16px; background:#fafbf8;
  color:#20352f; font-family:inherit; font-size:.9rem; line-height:1.5;
  --tmm-target:2.25rem;
}
.tmm-plate-preview * {box-sizing:border-box;}
.tmm-plate-embedded {max-width:none; margin:0; padding:0; border:0; border-radius:0; background:transparent;}
.tmm-plate-heading {font-size:.95rem; font-weight:600; margin:0 0 4px;}
.tmm-plate-caption {color:#435950; margin:0 0 .5rem;}
.tmm-table-view {margin:0 0 .75rem;}
.tmm-table-view summary {
  display:flex; align-items:center; flex-wrap:wrap; gap:.25rem .6rem;
  cursor:pointer; padding:.55rem .75rem; list-style:none; border-radius:.5rem;
  border:1px solid #acbfb7; background:#fff; color:#195f54; font-weight:600;
}
.tmm-table-view summary::-webkit-details-marker {display:none;}
.tmm-table-view summary::before {
  content:""; width:.5rem; height:.5rem; margin-inline:.1rem;
  border:solid currentColor; border-width:0 2px 2px 0; transform:rotate(-45deg);
}
.tmm-table-view[open] summary::before {transform:rotate(45deg);}
.tmm-table-view summary:hover {background:#edf4ef;}
.tmm-table-view summary span {margin-left:auto; font-weight:400; color:#435950;}
.tmm-table-view[open] + .tmm-visual {display:none;}
.tmm-table-scroll {max-height:24rem; overflow:auto; margin-top:.5rem;}
.tmm-table-scroll table {width:100%; table-layout:fixed; border-spacing:0; text-align:left;}
.tmm-table-scroll :is(th,td) {
  padding:.5rem .75rem; border-bottom:1px solid #d8e1dc; vertical-align:top;
  white-space:pre-wrap; overflow-wrap:anywhere;
}
.tmm-table-scroll th:first-child {width:5rem;}
.tmm-table-scroll thead th {position:sticky; top:0; background:#e6efea;}
.tmm-table-scroll tbody tr:nth-child(even) {background:#f3f6f3;}
.tmm-plate-scroll {
  overflow-x:auto; padding:.375rem; scroll-padding-inline:2.25rem .375rem;
}
.tmm-plate-grid {
  min-width:calc(1.5rem + var(--tmm-columns) * (var(--tmm-target) + .625rem));
  max-width:var(--tmm-grid-width); margin-inline:auto; display:grid; row-gap:.75rem;
}
.tmm-plate-row {
  display:grid; grid-template-columns:1.5rem repeat(var(--tmm-columns),minmax(0,1fr));
  gap:.625rem; align-items:center; justify-items:center;
}
.tmm-plate-axis {font-weight:600; color:#435950;}
.tmm-plate-axis:first-child {
  position:sticky; left:0; z-index:1; width:100%; text-align:center; background:#fafbf8;
}
.tmm-cell {width:100%;}
.tmm-well {
  position:relative; display:block; width:100%; aspect-ratio:1; border-radius:50%;
  margin:0; padding:0; font:inherit; color:#372451; appearance:none;
}
.tmm-well-empty, .tmm-legend-empty {border:1px dashed #707e78; background:#fff;}
.tmm-well-filled, .tmm-legend-dna {border:2px solid #64428b; background:#e6d9f7;}
button.tmm-well {cursor:pointer;}
button.tmm-well:hover {border-color:#143d35; border-width:3px;}
.tmm-cell[aria-selected="true"] {
  border-radius:.5rem; background:#dceae3; box-shadow:0 0 0 3px #dceae3, 0 0 0 4px #176859;
}
.tmm-plate-preview :is(button,summary,.tmm-table-scroll):focus-visible {
  outline:3px solid #064ca3; outline-offset:2px;
}
.tmm-cell:has(:focus-visible) {background:transparent; box-shadow:none;}
.tmm-dish-label {position:absolute; inset:0; display:grid; place-items:center; font-weight:600;}
.tmm-well-marker {
  position:absolute; inset:0; display:flex; align-items:center; justify-content:center;
  font-size:1.3rem; line-height:1; pointer-events:none;
}
.tmm-mass-symbol {font-family:Arial,"DejaVu Sans",sans-serif; line-height:1;}
.tmm-number-badge {
  display:inline-flex; align-items:center; justify-content:center;
  min-width:1.6em; height:1.6em; padding:0 .15em;
  border:1px solid currentColor; border-radius:50%; font-size:.8rem; font-weight:600;
}
.tmm-mass-explanation {
  margin:1rem 0 0; padding:.75rem; border:1px solid #d8e1dc; border-radius:.5rem;
  background:#fff; color:#384d46; overflow-wrap:anywhere;
}
.tmm-mass-explanation p {margin:0 0 8px;}
.tmm-plate-preview .tmm-mass-legend {list-style:none; padding:0; margin:0; display:flex; flex-direction:column; gap:5px;}
.tmm-mass-legend li {display:flex; align-items:center; gap:8px;}
.tmm-mass-legend .tmm-mass-symbol {display:inline-flex; justify-content:center; width:1.3rem; flex-shrink:0; font-size:1rem;}
.tmm-mass-legend .tmm-number-badge {flex-shrink:0;}
.tmm-plate-legend {
  display:flex; flex-wrap:wrap; gap:.5rem 1.25rem; margin-top:.8rem; color:#435950;
}
.tmm-plate-legend span {display:inline-flex; align-items:center; gap:.4rem;}
.tmm-legend-dot {width:1rem; height:1rem; border-radius:50%; display:inline-block;}
.tmm-well-details {
  display:flex; flex-wrap:wrap; gap:.25rem 1rem; margin-top:.75rem; padding:.75rem 1rem;
  color:#173c33; background:#e6efea; border-radius:.5rem;
}
.tmm-well-details span {flex:1 1 10rem; white-space:pre-wrap; overflow-wrap:anywhere;}
@media (pointer:coarse) {
  .tmm-plate-preview {--tmm-target:2.75rem;}
}
@media (forced-colors:active) {
  .tmm-cell[aria-selected="true"] .tmm-well {outline:2px solid Highlight; outline-offset:2px;}
  .tmm-plate-preview .tmm-cell button:focus-visible {outline:3px double Highlight;}
}
</style>"""

# Scope listeners to this particular preview. Keep this script constant and read
# displayed values only as plain text from the corresponding semantic table row.
_SCRIPT = """<script>
(() => {
  const preview = document.currentScript.parentElement;
  const grid = preview.querySelector(".tmm-plate-grid");
  const wells = Array.from(grid.querySelectorAll("[data-well]"));
  const columns = Number(grid.dataset.columns);
  const rows = preview.querySelector("tbody").rows;
  const panel = preview.querySelector(".tmm-well-details");
  let selected = grid.querySelector('[tabindex="0"]');

  function select(well) {
    if (well === selected) return;
    selected.tabIndex = -1;
    selected.parentElement.setAttribute("aria-selected", "false");
    selected = well;
    selected.tabIndex = 0;
    selected.parentElement.setAttribute("aria-selected", "true");
    panel.querySelector("strong").textContent = "Well " + well.dataset.well;
    panel.querySelector("span").textContent = rows[wells.indexOf(well)].cells[1].textContent;
  }

  grid.addEventListener("focusin", event => select(event.target));
  grid.addEventListener("click", event => {
    const well = event.target.closest("[data-well]");
    if (well) well.focus();  // Tap/click does not always focus a button in Safari.
  });
  grid.addEventListener("keydown", event => {
    if (event.altKey || event.metaKey || event.shiftKey) return;
    const i = wells.indexOf(event.target);
    const column = i % columns;
    let next = i;
    switch (event.key) {
      case "ArrowLeft": if (column > 0) next--; break;
      case "ArrowRight": if (column < columns - 1) next++; break;
      case "ArrowUp": if (i >= columns) next -= columns; break;
      case "ArrowDown": if (i + columns < wells.length) next += columns; break;
      case "Home": next = event.ctrlKey ? 0 : i - column; break;
      case "End": next = event.ctrlKey ? wells.length - 1 : i - column + columns - 1; break;
      default: return;
    }
    event.preventDefault();
    if (next !== i) wells[next].focus();
  });
})();
</script>"""


def _mass_text(mass) -> str:
    """Keep distinct decimal mass sets readable without rounding them together."""
    text = format(mass, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _marker_html(symbol: str, numbered: bool) -> str:
    css_class = "tmm-number-badge" if numbered else "tmm-mass-symbol"
    return f'<span class="{css_class}" aria-hidden="true">{escape(symbol)}</span>'


def plate_preview_html(
    long_df: pd.DataFrame | None = None,
    wells_df: pd.DataFrame | None = None,
    *, embedded: bool = False, reagent: str = "L2000", plate_type: int = 48,
) -> str:
    """Return the selected full grid using ``standardize_plate_csv`` frames.

    Call without data for the initial empty preview. Positive masses populate
    wells; repeated plasmid entries at the same physical well are summed.
    Empty template wells outside the selected geometry are ignored.
    Use ``embedded=True`` inside the app's card with its preview selector.
    Multiple DNA totals get the same group markers as the L2000 workbook;
    ``reagent`` selects the explanation, since LT1 exports do not use them.
    """
    plate_format = get_plate_format(plate_type)
    components: dict[tuple[str, int], dict[str, float]] = {}
    if long_df is not None:
        for record in long_df.to_dict("records"):
            position = parse_well(record["Well"])
            mass = float(record["Mass_ng"])
            if not math.isfinite(mass) or mass <= 0:
                continue
            if not plate_format.contains(*position):
                raise ValueError(f"Well {record['Well']} contains DNA outside the selected "
                                 f"{plate_format.label} layout ({plate_format.well_range}).")
            name = str(record["Plasmid"])
            amounts = components.setdefault(position, {})
            amounts[name] = amounts.get(name, 0) + mass

    groups = group_dna_masses(long_df)
    show_markers = len(groups) > 1
    numbered = len(groups) > 5
    group_label = "Bulk transfectant mix" if reagent == "L2000" and not numbered else "DNA mass set"
    well_groups = {
        parse_well(well): group
        for group in groups for well in group["Wells"]
    } if show_markers else {}

    loaded = long_df is not None
    selected = min(components, default=("A", 1))
    classes = "tmm-plate-preview tmm-plate-embedded" if embedded else "tmm-plate-preview"
    heading = ("Single well (dish) preview" if plate_type == 1 else f"{plate_format.label} plate preview")
    well_size = min(140, max(36, round(368 / len(plate_format.columns))))
    grid_width = min(616, 24 + len(plate_format.columns) * (well_size + 10))
    style = f"--tmm-columns:{len(plate_format.columns)};--tmm-grid-width:{grid_width}px"
    parts = [_STYLE, f'<section class="{classes}" aria-label="{heading}" style="{style}">']
    if not embedded:
        parts.append(f'<h3 class="tmm-plate-heading">{heading}</h3>')

    # Use identical row-major order and contents in the grid and table.
    table_rows = []
    details = ""
    grid_role = 'role="grid" aria-label="Wells"' if loaded else 'aria-hidden="true"'
    grid = [f'<div class="tmm-plate-grid" data-columns="{len(plate_format.columns)}" {grid_role}>',
            '<div class="tmm-plate-row" role="row"><span class="tmm-plate-axis" '
            'role="columnheader" aria-label="Row"></span>']
    for col in plate_format.columns:
        grid.append(f'<span class="tmm-plate-axis" role="columnheader">{col}</span>')
    grid.append('</div>')
    for row in plate_format.rows:
        grid.append(f'<div class="tmm-plate-row" role="row"><span class="tmm-plate-axis" role="rowheader">{row}</span>')
        for col in plate_format.columns:
            well = f"{row}{col}"
            if not loaded:
                dish_label = '<span class="tmm-dish-label">A1</span>' if plate_type == 1 else ""
                attributes = 'role="img" aria-label="Well A1. No DNA"' if plate_type == 1 else 'aria-hidden="true"'
                grid.append(f'<div class="tmm-well tmm-well-empty" data-well="{well}" {attributes}>{dish_label}</div>')
                continue

            amounts = components.get((row, col), {})
            entries = [f"{name}: {mass:.12g} ng" for name, mass in amounts.items()] or ["No DNA"]
            group = well_groups.get((row, col))
            marker_attributes = ""
            if group:
                total = _mass_text(group["Total DNA_ng"])
                entries.extend([f"Total DNA: {total} ng", f'{group_label} {group["Number"]} ({group["Symbol"]})'])
                marker_attributes = f' data-mass-group="{group["Number"]}" data-total-dna="{total}"'
            contents = escape("\n".join(entries))
            table_rows.append(f'<tr><th scope="row">{well}</th><td>{contents}</td></tr>')
            active = (row, col) == selected
            if active:
                details = (f'<div class="tmm-well-details"><strong>Well {well}</strong>'
                           f'<span>{contents}</span></div>')
            state = "filled" if amounts else "empty"
            accessible_text = escape(f"Well {well}. " + "; ".join(entries), quote=True)
            grid.append(f'<div class="tmm-cell" role="gridcell" aria-selected="{str(active).lower()}">'
                        f'<button type="button" class="tmm-well tmm-well-{state}" data-well="{well}" '
                        f'tabindex="{0 if active else -1}" aria-label="{accessible_text}"{marker_attributes}>')
            if plate_type == 1:
                grid.append('<span class="tmm-dish-label" aria-hidden="true">A1</span>')
            if group:
                grid.append('<span class="tmm-well-marker" aria-hidden="true">'
                            + _marker_html(group["Symbol"], numbered) + '</span>')
            grid.append('</button></div>')
        grid.append('</div>')
    grid.append('</div>')

    # The disclosure comes first so users can bypass the grid, including when
    # scripting is unavailable. Collapsing the table restores the selected well.
    if loaded:
        count = f"{len(components)} of {plate_type} wells with DNA"
        if plate_type == 1:
            count = "DNA present" if components else "No DNA"
        parts.append('<details class="tmm-table-view"><summary>Table view '
                     f'<span>{count}</span>'
                     '</summary><div class="tmm-table-scroll" tabindex="0" role="region" aria-label="All wells">'
                     f'<table aria-label="{heading}"><thead><tr><th scope="col">Well</th>'
                     '<th scope="col">Contents</th></tr></thead><tbody>')
        parts.extend(table_rows)
        parts.append('</tbody></table></div></details>')
    parts.append('<div class="tmm-visual">')
    if not loaded:
        parts.append('<p class="tmm-plate-caption">Choose a plate CSV to populate this preview.</p>')
    elif plate_type != 1:
        parts.append('<p class="tmm-plate-caption">Select a well or use the arrow keys to see details below.</p>')
    parts.append('<div class="tmm-plate-scroll">')
    parts.extend(grid)
    parts.append('</div><div class="tmm-plate-legend">'
                 '<span><i class="tmm-legend-dot tmm-legend-dna"></i>DNA present</span>'
                 '<span><i class="tmm-legend-dot tmm-legend-empty"></i>No DNA</span>'
                 '</div>')
    parts.extend([details, '</div>'])
    if show_markers:
        if numbered:
            explanation = (f"This plate contains {len(groups)} total DNA mass sets. Numbered circle badges identify "
                           "every set because there are more than five. L2000 Excel export supports at most five sets per plate.")
            if reagent == "LT1":
                explanation += " These LT1 markers are preview-only and do not appear in the Excel output."
        elif reagent == "LT1":
            explanation = ("Shapes identify different total DNA masses per well on this plate. "
                           "These LT1 markers are preview-only and do not appear in the Excel output.")
        else:
            explanation = ("Shapes identify different total DNA masses per well on this plate. "
                           "Each shape matches its bulk transfectant mix and preparation recipe in the L2000 Excel output.")
        parts.append('<aside class="tmm-mass-explanation" role="note" aria-label="DNA mass groups">'
                     f'<p>{explanation}</p><ul class="tmm-mass-legend">')
        for group in groups:
            well_count = len(group["Wells"])
            description = (f'{group_label} {group["Number"]} · {_mass_text(group["Total DNA_ng"])} ng DNA/well'
                           f' · {well_count} {"well" if well_count == 1 else "wells"}')
            parts.append(f'<li>{_marker_html(group["Symbol"], numbered)}<span>{description}</span></li>')
        parts.append('</ul></aside>')
    if loaded:
        parts.append(_SCRIPT)
    parts.append('</section>')
    return "".join(parts)
