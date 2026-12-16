"""Presentation tests for the per-file save controls, independent of workbook generation."""
from unittest.mock import Mock

from streamlit.testing.v1 import AppTest

import results_ui
import workflow


def _results_page():
    import streamlit as st
    from results_ui import show_result

    show_result(st.session_state.result, {}, st.session_state.folder, lambda exc: st.error(str(exc)))


def _start(monkeypatch, folder, sources):
    monkeypatch.setattr(results_ui, "_preview", lambda artifact, config: None)
    at = AppTest.from_function(_results_page)
    at.session_state.result = {
        "elapsed": 0, "wells": 0, "entries": 0, "plasmids": 0, "warnings": [],
        "artifacts": [{"plate_name": "plate.csv", "plate_path": f"/{source}/plate.csv",
                       "name": f"{source}.xlsx", "bytes": b"test", "reagent": "test"}
                      for source in sources],
    }
    at.session_state.folder = folder
    at.run()
    assert not at.exception
    return at


def test_duplicate_filenames_and_folder_specific_progress(monkeypatch, tmp_path):
    other = tmp_path / "Other"
    other.mkdir()
    at = _start(monkeypatch, tmp_path, ["First", "Second"])
    assert len({b.label for b in at.button}) == 2
    for source, button, preview in zip(["First", "Second"], at.button, at.expander, strict=True):
        assert "plate.csv" in button.label and source in button.label
        assert source in preview.label
        assert not preview.button
    assert at.get("progress")[0].proto.text.startswith("0 of 2 saved")

    at.button[0].click().run()
    assert at.get("progress")[0].proto.text.startswith("1 of 2 saved")
    assert at.button[0].label.startswith("Save another copy")
    assert at.button[1].label.startswith("Save workbook")
    at.session_state.folder = other
    at.run()
    assert at.get("progress")[0].proto.text.startswith("0 of 2 saved")
    assert not list(other.iterdir())
    at.button[0].click().run()
    at.button[1].click().run()
    assert at.get("progress")[0].proto.text.startswith("2 of 2 saved")

    at.session_state.folder = tmp_path
    at.run()
    assert at.get("progress")[0].proto.text.startswith("1 of 2 saved")
    assert at.button[0].label.startswith("Save another copy")
    assert any(str(tmp_path / "First.xlsx") in caption.value for caption in at.caption)
    assert len(list(tmp_path.glob("*.xlsx"))) == 1


def test_failed_repeat_preserves_prior_save_without_automatic_retry(monkeypatch, tmp_path):
    at = _start(monkeypatch, tmp_path, ["First"])
    at.button[0].click().run()
    failure = Mock(side_effect=PermissionError("Cannot save another copy"))
    monkeypatch.setattr(workflow, "save_artifact", failure)
    at.button[0].click().run()
    at.run()
    failure.assert_called_once()
    assert at.button[0].label.startswith("Retry save for plate.csv")
    assert at.error[0].value == "Cannot save another copy"
    assert at.get("progress")[0].proto.text.startswith("1 of 1 saved")
    assert any(str(tmp_path / "First.xlsx") in caption.value for caption in at.caption)
    assert not any("Workbook saved" in item.value for item in at.success)
