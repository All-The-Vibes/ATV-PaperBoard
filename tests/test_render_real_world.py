"""tests/test_render_real_world.py — Phase 7a real-world render tests.

Covers the three bugs fixed in RW-4/7, RW-5, and RW-6:
  - _default_body_html() for rows / body_md / body_html / fallback
  - lint_passed filters info-only findings correctly
  - meta.yaml has both `harness` and `generator` fields
"""
from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import yaml

MINIMAL_DESIGN = Path(__file__).parent / "fixtures" / "compliant" / "minimal.DESIGN.md"
PAPERBOARD_DESIGN = Path(__file__).parent.parent / "core" / "designs" / "paperboard.DESIGN.md"
MERIDIAN_DESIGN = Path(__file__).parent.parent / "core" / "designs" / "meridian.DESIGN.md"


def _render(input_data: dict, design: Path = MINIMAL_DESIGN, tier: str = "pico") -> tuple[dict, Path]:
    from core.render import render_artifact
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        triple = render_artifact(input_data, design, tier=tier, output_dir=tmpdir)
        # Read files before tmp is deleted
        triple["_html"] = triple["html_path"].read_text(encoding="utf-8")
        triple["_meta"] = yaml.safe_load(triple["meta_path"].read_text(encoding="utf-8"))
    return triple


# ── RW-4/7: body dispatch ─────────────────────────────────────────────────────

def test_rows_input_renders_table():
    triple = _render({
        "title": "Table Test",
        "rows": [{"a": 1, "b": 2}, {"a": 3, "b": 4}],
    })
    html = triple["_html"]
    assert "<table>" in html
    assert "<th>a</th>" in html
    assert "<td>1</td>" in html
    assert "<td>3</td>" in html
    assert "<td>4</td>" in html


def test_readme_quick_start_columns_rows_shape_renders_table():
    triple = _render({
        "title": "Hello",
        "columns": ["item", "status"],
        "rows": [["paperboard", "ok"]],
    })
    html = triple["_html"]
    assert "<table>" in html
    assert "<th>item</th>" in html
    assert "<th>status</th>" in html
    assert "<td>paperboard</td>" in html
    assert "<td>ok</td>" in html
    assert "&quot;columns&quot;" not in html


def test_body_md_input_converted():
    triple = _render({
        "title": "MD Test",
        "body_md": "# Hello\n\nWorld",
    })
    html = triple["_html"]
    assert "<h1>Hello</h1>" in html
    assert "<p>" in html
    assert "World" in html


def test_body_md_tables_get_responsive_labels():
    triple = _render({
        "title": "MD Table Test",
        "body_md": "| Skill | Source |\n|---|---|\n| /ce-work | compound-engineering |",
    })
    html = triple["_html"]
    assert 'class="md"' in html
    assert 'data-label="Skill"' in html
    assert 'data-label="Source"' in html


def test_body_html_passthrough():
    triple = _render({
        "title": "HTML Passthrough",
        "body_html": "<p>raw</p>",
    })
    assert "<p>raw</p>" in triple["_html"]


def test_fallback_dumps_json():
    triple = _render({
        "title": "Fallback Test",
        "some_key": "some_value",
    })
    html = triple["_html"]
    assert "<pre>" in html
    assert "some_key" in html


def test_html_escaping():
    triple = _render({
        "title": "XSS Test",
        "rows": [{"col": '<script>alert(1)</script>'}],
    })
    html = triple["_html"]
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


# ── RW-6: meta harness/generator fields ──────────────────────────────────────

def test_meta_harness_field():
    triple = _render({"title": "Meta Test", "body_html": "<p>hi</p>"})
    meta = triple["_meta"]
    assert "generator" in meta
    assert meta["generator"] == "atv-paperboard/0.1.0"
    assert "harness" in meta
    # harness must be a known value or at least a non-empty string
    assert isinstance(meta["harness"], str)
    assert len(meta["harness"]) > 0


# ── RW-5: info-only findings don't block lint_passed ─────────────────────────

def test_meta_lint_passed_with_info_only():
    """Render against paperboard.DESIGN.md; info-level token-count findings must not block."""
    if not PAPERBOARD_DESIGN.exists():
        pytest.skip("designs/paperboard.DESIGN.md not found")
    triple = _render(
        {"title": "Lint Info Test", "body_html": "<p>test</p>"},
        design=PAPERBOARD_DESIGN,
    )
    meta = triple["_meta"]
    # If bridge is available, lint_passed should be True (info findings are non-blocking).
    # If bridge is not available, lint_passed is False by design — skip assertion.
    try:
        from core import (
            bridge as _bridge,  # noqa: F401  (import-only probe for bridge availability)
        )

        assert _bridge is not None
        assert meta["lint_passed"] is True, f"lint_passed was False; meta={meta}"
    except ImportError:
        pytest.skip("core.bridge not available; skipping lint_passed assertion")


def test_default_design_resolves_to_paperboard_style():
    """CLI default should be PaperBoard; Meridian is opt-in via --style."""
    from core.cli import _resolve_design

    assert _resolve_design(None, style_arg=None).name == "paperboard.DESIGN.md"
    assert _resolve_design(None, style_arg="meridian").name == "meridian.DESIGN.md"
    assert _resolve_design(None, style_arg="atv").name == "atv.DESIGN.md"


def test_markdown_front_metadata_is_topbar_context(tmp_path: Path):
    """Proposal metadata should not become the visual lede paragraph."""
    from core.cli import _load_input

    md = tmp_path / "proposal.md"
    md.write_text(
        "# Harness Alignment Proposal\n\n"
        "**Author:** Steph Schofield\n"
        "**Status:** Draft for discussion\n"
        "**Decision requested:** today\n\n"
        "A proposal for how we standardize the harness.\n",
        encoding="utf-8",
    )

    data = _load_input(str(md))
    assert data["title"] == "Harness Alignment Proposal"
    assert data["brand"] == "Harness Alignment Proposal"
    assert data["status_tag"] == "Draft for discussion"
    assert "**Author:**" not in data["body_md"]
    assert "A proposal for how we standardize" in data["body_md"]


def test_atv_proposal_components_render():
    """Proposal-style components should render as designed document primitives."""
    if not MERIDIAN_DESIGN.exists():
        pytest.skip("designs/meridian.DESIGN.md not found")

    triple = _render(
        {
            "title": "Proposal Component Test",
            "sections": [
                {
                    "kind": "decision-card",
                    "kicker": "Decision requested",
                    "title": "Adopt Option C.",
                    "body": "Use the curated package.",
                    "items": ["Lean package", "Team-owned bar", "Private personal layer"],
                },
                {
                    "kind": "option-cards",
                    "rows": [
                        {"label": "Option A", "title": "Status quo", "body": "Mixed harness.", "verdict": "Not viable."},
                        {"label": "Option C", "title": "Curated package", "body": "Right-sized.", "verdict": "Proposed.", "proposed": True},
                    ],
                },
                {
                    "kind": "file-tree",
                    "rows": [
                        {"path": "repo/", "note": "root", "kind": "dir"},
                        {"path": ".github/skills/", "note": "team standard", "kind": "dir", "depth": 1},
                    ],
                },
                {
                    "kind": "status-table",
                    "rows": [{"phase": "Review", "status": "PASS"}],
                },
            ],
        },
        design=MERIDIAN_DESIGN,
        tier="atv",
    )
    html = triple["_html"]
    assert 'class="decision-card"' in html
    assert 'class="option-card proposed"' in html
    assert 'class="file-tree"' in html
    assert 'data-label="status"' in html


def test_atv_template_css_braces_are_balanced():
    """Regression: the atv template should not emit stray CSS braces."""
    triple = _render(
        {"title": "Balanced CSS", "body_html": "<p>hello</p>"},
        design=PAPERBOARD_DESIGN,
        tier="atv",
    )
    html = triple["_html"]
    style = html.split("<style>", 1)[1].split("</style>", 1)[0]

    assert style.count("{") == style.count("}")


def test_new_proposal_sections_escape_undocumented_html_fields():
    """Regression: new section text fields must not execute raw HTML by default."""
    payload = '<img src=x onerror="alert(1)">'
    triple = _render(
        {
            "title": "Escaping Test",
            "sections": [
                {
                    "kind": "option-cards",
                    "rows": [
                        {
                            "label": "Option X",
                            "title": "Raw HTML",
                            "body": payload,
                            "verdict": payload,
                        },
                    ],
                },
                {
                    "kind": "file-tree",
                    "rows": [{"path": "repo/", "note": payload, "kind": "dir"}],
                },
            ],
        },
        design=PAPERBOARD_DESIGN,
        tier="atv",
    )
    html = triple["_html"]

    assert payload not in html
    assert '<img src=x onerror="alert(1)">' not in html
    assert '&lt;img src=x onerror=&quot;alert(1)&quot;&gt;' in html
