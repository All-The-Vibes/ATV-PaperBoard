"""core/render.py — RENDER pillar for atv-paperboard.

Converts input data + a DESIGN.md path into a paired HTML + DESIGN.md + meta.yaml triple.

Input contract:
  input_data['title']     — required, string used for slug + <title>
  input_data['subtitle']  — optional, rendered as <h2> below title
  input_data['body_html'] — already-rendered HTML; takes precedence if present
  input_data['body_md']   — markdown; converted via a tiny built-in converter
  input_data['rows']      — list of dicts, or list rows paired with input_data['columns'];
                           rendered as a table (column order = first-row keys or columns)

If none of body_html/body_md/rows is present, the body falls back to a
formatted JSON dump so the artifact is still self-explanatory.

API surface used:
  bridge.export(design_path: Path, fmt: str) -> dict
  bridge.lint(design_path: Path) -> dict   ({findings: [...], summary: {...}})
  detect.detect_harness() -> str
"""
from __future__ import annotations

import datetime
import hashlib
import html as _html_lib
import http.server
import json
import os
import re
import sys
import threading
import warnings
import webbrowser
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, FileSystemLoader

# ── Constants ────────────────────────────────────────────────────────────────

_TEMPLATES_DIR = Path(__file__).parent / "templates"
_DEFAULT_DESIGN = Path(__file__).parent / "designs" / "paperboard.DESIGN.md"
_TIER_TEMPLATES = {
    "pico": "pico-tier.html.j2",
    "daisy": "daisy-tier.html.j2",
    "atv": "atv-tier.html.j2",
}
_GENERATOR = "atv-paperboard/0.1.0"

# daisyUI uses short HSL-component CSS vars; Pico uses longer semantic names.
_PICO_TOKEN_MAP: dict[str, str] = {
    "--color-primary": "--pico-primary",
    "--color-primary-500": "--pico-primary",
    "--color-secondary": "--pico-secondary",
    "--color-secondary-500": "--pico-secondary",
    "--color-background": "--pico-background-color",
    "--color-foreground": "--pico-color",
    "--color-muted": "--pico-muted-color",
    "--color-border": "--pico-border-color",
    "--color-border-500": "--pico-border-color",
    # Pico also reads `--pico-muted-border-color` for the footer divider and other
    # subtle separators; map our `colors.border` token to it as well.
    "--font-family": "--pico-font-family",
    "--font-size": "--pico-font-size",
    # Heading family/size aliases: DESIGN.md `typography.body` is emitted as
    # `--font-family-body` by the flattener (typography uses body/heading/mono
    # role names, not sans/DEFAULT), so a generic `--font-family` alias never
    # fires through the flattener's `sans`/`DEFAULT` early-return. Map the
    # role-specific keys directly so Pico's font stack actually changes.
    "--font-family-body": "--pico-font-family",
    "--font-size-body": "--pico-font-size",
    "--color-accent": "--pico-contrast",
    "--color-accent-500": "--pico-contrast",
}

_DAISY_TOKEN_MAP: dict[str, str] = {
    "--color-primary": "--p",
    "--color-primary-500": "--p",
    "--color-secondary": "--s",
    "--color-secondary-500": "--s",
    "--color-accent": "--a",
    "--color-accent-500": "--a",
    "--color-background": "--b1",
    "--color-foreground": "--bc",
    "--color-muted": "--b3",
    "--color-border": "--b2",
    "--font-family": "--font-family",
    "--font-size": "--font-size",
    "--font-family-body": "--font-family",
    "--font-size-body": "--font-size",
}

# The atv tier reads tokens by their semantic names (--color-primary,
# --color-background, etc.) directly in the template. Use an empty rename map
# so every flattened key is passed through unchanged. Previously the atv tier
# fell through to _DAISY_TOKEN_MAP which renamed --color-primary → --p,
# silently severing the link between the DESIGN.md `colors.primary` token
# and the rendered --accent CSS variable (Audit 2026-05-16).
_ATV_TOKEN_MAP: dict[str, str] = {}


# ── Public API ────────────────────────────────────────────────────────────────


def render_artifact(
    input_data: dict[str, Any],
    design_path: Path,
    tier: str = "pico",
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Render a paired HTML + DESIGN.md + meta.yaml triple.

    Args:
        input_data: Arbitrary dict (title, body_html, components, etc.).
        design_path: Path to the DESIGN.md sidecar to use.
        tier: CSS framework tier — ``'pico'`` or ``'daisy'``.
        output_dir: Where to write the triple; defaults to CWD/paperboard-artifacts.

    Returns:
        dict with keys: html_path, design_path, meta_path, slug.
    """
    if tier not in _TIER_TEMPLATES:
        raise ValueError(f"Unknown tier {tier!r}. Choose from: {list(_TIER_TEMPLATES)}")

    # Resolve output directory
    if output_dir is None:
        output_dir = Path.cwd() / "paperboard-artifacts"
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    title = str(input_data.get("title", "Untitled Artifact"))
    slug = _slugify(title)

    # Ensure slug uniqueness within output_dir
    slug = _unique_slug(slug, output_dir)

    # Export tokens from DESIGN.md.
    #
    # Strategy: try the Node bridge first (authoritative — full Tailwind export
    # semantics from @google/design.md). If the bridge is unavailable for ANY
    # reason (module missing, node missing, node_modules not installed, lint
    # findings, JSON parse error), fall back to a pure-Python YAML reader so the
    # render still applies design tokens. The bridge governs lint_passed; the
    # YAML fallback assumes lint_passed=False since it can't run the upstream
    # lint rules.
    tokens: dict[str, str] = {}
    lint_passed = False
    bridge_ok = False
    try:
        from core import bridge as _bridge  # noqa: PLC0415

        export_dict = _bridge.export(design_path, fmt="tailwind")
        tokens = tokens_from_export(export_dict, tier=tier)
        lint_result = _bridge.lint(design_path)
        findings = lint_result.get("findings", [])
        blocking = [f for f in findings if isinstance(f, dict) and f.get("severity") in ("error", "warning")]
        lint_passed = len(blocking) == 0
        bridge_ok = True
    except Exception:
        bridge_ok = False

    if not bridge_ok:
        # Pure-Python fallback: parse the DESIGN.md YAML frontmatter directly
        # and synthesize a Tailwind-shaped dict so tokens_from_export() still
        # produces the right CSS variables for the active tier.
        try:
            synthetic_export = _export_from_design_yaml(design_path)
            tokens = tokens_from_export(synthetic_export, tier=tier)
        except Exception:
            tokens = {}

    # Resolve destination paths
    html_path = output_dir / f"{slug}.html"
    dest_design_path = output_dir / f"{slug}.DESIGN.md"
    meta_path = output_dir / f"{slug}.meta.yaml"

    # Copy DESIGN.md sidecar
    design_content = Path(design_path).read_text(encoding="utf-8")
    dest_design_path.write_text(design_content, encoding="utf-8")

    # Render HTML via Jinja2
    body_html = _default_body_html(input_data)
    env = Environment(loader=FileSystemLoader(str(_TEMPLATES_DIR)), autoescape=False)
    template = env.get_template(_TIER_TEMPLATES[tier])
    template_ctx: dict[str, Any] = {
        "title": title,
        "tokens": tokens,
        "body_html": body_html,
        "design_md_path": dest_design_path.name,
    }
    # The atv tier supports a topbar with brand / breadcrumb / status pill.
    if tier == "atv":
        template_ctx["brand"] = input_data.get("brand", "atv-paperboard")
        template_ctx["breadcrumb"] = input_data.get("breadcrumb", "")
        template_ctx["status_tag"] = input_data.get("status_tag", "rendered")
    html_content = template.render(**template_ctx)
    html_path.write_text(html_content, encoding="utf-8")

    # ── Visual-application check ──
    # If the input carried prose body content (body_md/body_html), verify the
    # rendered HTML contains CSS rules that actually style semantic elements.
    # This catches the daisy-template-style failure mode where body_html is
    # embedded into a container that has no typography rules and the framework
    # reset (Tailwind preflight) strips default browser styling, producing a
    # visibly broken render that the schema-only lint cannot detect.
    visual_findings: list[str] = []
    if "body_md" in input_data or "body_html" in input_data:
        if not _has_body_typography(html_content):
            visual_findings.append(
                "rendered HTML has no CSS rules styling h1-h6/p/ul/ol/pre/blockquote/code; "
                "body content will appear unstyled. Add typography rules to the tier template."
            )
            lint_passed = False

    # Write meta.yaml sidecar
    meta: dict[str, Any] = {
        "created_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "generator": _GENERATOR,
        "harness": _detect_harness_safe(),
        "design": str(design_path),
        "tier": tier,
        "slug": slug,
        "lint_passed": lint_passed,
    }
    if visual_findings:
        meta["lint_findings"] = visual_findings
    meta_path.write_text(yaml.dump(meta, sort_keys=True), encoding="utf-8")

    return {
        "html_path": html_path,
        "design_path": dest_design_path,
        "meta_path": meta_path,
        "slug": slug,
    }


def tokens_from_export(export_dict: dict[str, Any], tier: str = "pico") -> dict[str, str]:
    """Token-rename layer: Tailwind export → CSS vars for the active tier.

    The ``@google/design.md export --format tailwind`` output is a dict like::

        {
          "colors": {"primary": {"500": "#3B82F6"}, ...},
          "fontFamily": {"sans": ["system-ui", ...]},
          ...
        }

    This function flattens that into ``--color-primary-500``-style keys first,
    then maps them through the tier-specific rename map.

    Args:
        export_dict: Raw dict from ``bridge.export(format='tailwind')``.
        tier: ``'pico'``, ``'daisy'``, or ``'atv'``.

    Returns:
        Flat dict of CSS variable name → value (e.g. ``{'--pico-primary': '#3B82F6'}``).
    """
    rename_map: dict[str, str]
    if tier == "pico":
        rename_map = _PICO_TOKEN_MAP
    elif tier == "atv":
        rename_map = _ATV_TOKEN_MAP
    else:
        rename_map = _DAISY_TOKEN_MAP
    flat = _flatten_tailwind(export_dict)
    result: dict[str, str] = {}
    for tw_var, value in flat.items():
        dest = rename_map.get(tw_var)
        if dest:
            result[dest] = value
        else:
            # Pass through unknown vars with the tier prefix stripped
            result[tw_var] = value
    return result


# ── Internal helpers ──────────────────────────────────────────────────────────


def _export_from_design_yaml(design_path: Path) -> dict[str, Any]:
    """Pure-Python fallback that reads DESIGN.md YAML frontmatter and synthesizes
    a Tailwind-shaped export dict compatible with ``_flatten_tailwind()``.

    Used when the @google/design.md Node bridge is unavailable (node missing,
    node_modules not installed, etc.). The fallback supports color and typography
    tokens — the same subset v0.1.0 promises to render. Spacing/rounded tokens
    are read but not currently consumed by the Pico/Daisy CSS-var maps.

    Frontmatter shape expected (matches designs/*.DESIGN.md)::

        colors:
          primary: "#1A1A1A"
          secondary: "#3B82F6"
          ...
        typography:
          body: {fontFamily: "system-ui, ...", fontSize: 16px, ...}
          heading: {...}
          mono: {...}

    Returns the same shape ``bridge.export(fmt='tailwind')`` returns so the
    downstream ``tokens_from_export()`` codepath stays identical.
    """
    text = Path(design_path).read_text(encoding="utf-8")
    # Frontmatter is the block between the first two '---' lines.
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    frontmatter_yaml = text[3:end]
    try:
        fm = yaml.safe_load(frontmatter_yaml) or {}
    except yaml.YAMLError:
        return {}
    if not isinstance(fm, dict):
        return {}

    export: dict[str, Any] = {"colors": {}, "fontFamily": {}, "fontSize": {}}

    # Colors: scalar hex → {"DEFAULT": "#...", "500": "#..."} so both shaded
    # and unshaded forms flatten correctly.
    colors = fm.get("colors") or {}
    if isinstance(colors, dict):
        for name, value in colors.items():
            if isinstance(value, str):
                export["colors"][name] = {"DEFAULT": value, "500": value}
            elif isinstance(value, dict):
                export["colors"][name] = value

    # Typography: pull fontFamily and fontSize from the body/heading/mono blocks.
    typography = fm.get("typography") or {}
    if isinstance(typography, dict):
        for role_name, role_key in (("sans", "body"), ("heading", "heading"), ("mono", "mono")):
            block = typography.get(role_key)
            if not isinstance(block, dict):
                continue
            ff = block.get("fontFamily")
            if isinstance(ff, str):
                # Split comma-separated list into the array form _flatten_tailwind expects.
                export["fontFamily"][role_name] = [s.strip().strip('"') for s in ff.split(",")]
            fs = block.get("fontSize")
            if isinstance(fs, str | int | float):
                size_key = "base" if role_key == "body" else role_key
                export["fontSize"][size_key] = str(fs)

    return export


def _detect_harness_safe() -> str:
    """Return the detected harness string, or 'standalone' on ImportError."""
    try:
        from core.detect import detect_harness  # noqa: PLC0415
        return detect_harness()
    except (ImportError, Exception):
        return "standalone"


def _has_body_typography(html_content: str) -> bool:
    """Return True if the rendered HTML has CSS rules styling semantic body elements.

    Two satisfying signals:

    1. Inline ``<style>`` blocks contain rules whose selectors include any of
       h1-h6, p, ul, ol, li, pre, code, blockquote, table (in any selector
       context — bare ``h2``, scoped ``.pb-content h2``, combined lists, etc.).
    2. External stylesheet links to a known framework that ships default
       typography for semantic HTML (e.g. pico.css). Daisy/Tailwind do NOT
       count: Tailwind's preflight reset *strips* default typography without
       restoring it, which is the failure mode this check exists to catch.

    The absence of both signals is the daisy-template failure mode: body_html
    gets dumped into an unstyled container and renders as a wall of monospace
    text the schema-only lint cannot detect.
    """
    # Signal 1: inline <style> rules
    styles = re.findall(r"<style[^>]*>(.*?)</style>", html_content, re.DOTALL | re.IGNORECASE)
    if styles:
        combined = "\n".join(styles)
        pattern = re.compile(
            r"(?:^|[\s,>+~])(?:h[1-6]|p|ul|ol|li|pre|code|blockquote|table|tbody|thead|th|td)"
            r"\s*[,{]",
            re.MULTILINE,
        )
        if pattern.search(combined):
            return True

    # Signal 2: external stylesheet from a framework that styles semantic HTML
    # by default. Tailwind/daisyUI are intentionally excluded — Tailwind's
    # preflight reset strips default styling without adding it back, so the
    # tier template must provide its own inline rules.
    link_pattern = re.compile(
        r"<link[^>]+href=[\"'][^\"']*"
        r"(?:pico(?:css)?\.|picocss/pico|/pico@|/pico\.min\.css|"
        r"bootstrap(?:\.|/dist/|@)|"
        r"sakura\.css|simple\.css|water\.css|spectre\.css|tufte\.css)",
        re.IGNORECASE,
    )
    return bool(link_pattern.search(html_content))


def _default_body_html(input_data: dict[str, Any]) -> str:
    """Convert input_data to an HTML body string.

    Priority:
      1. sections   — rich atv-tier section graph (hero / sec / stack-list / dep-list / q-list / steps / code-shell / color-strip / fit-row / anti / checklist / callout / props-table / file-path / subhead)
      2. body_html  — returned as-is.
      3. body_md    — converted via tiny built-in markdown converter.
      4. rows       — rendered as an HTML <table>.
      5. fallback   — <pre><code> with JSON dump.

    A header section (h1 title + h2 subtitle) is always prepended UNLESS
    `sections` is supplied (those sections own their own headers via the hero kind).
    """
    parts: list[str] = []

    # Rich section graph (atv tier)
    sections = input_data.get("sections")
    if sections and isinstance(sections, list):
        for section in sections:
            if not isinstance(section, dict):
                continue
            kind = section.get("kind", "")
            emitter = _SECTION_EMITTERS.get(kind)
            if emitter:
                parts.append(emitter(section))
        return "\n".join(parts)

    title = input_data.get("title")
    subtitle = input_data.get("subtitle")
    has_body_md = "body_md" in input_data
    # When body_md is supplied, the markdown body carries its own H1; skip the
    # standalone title injection so we don't double-render the heading.
    if title and not has_body_md:
        parts.append(f"<h1>{_html_lib.escape(str(title))}</h1>")
    if subtitle and not has_body_md:
        parts.append(f"<h2>{_html_lib.escape(str(subtitle))}</h2>")

    if "body_html" in input_data:
        parts.append(str(input_data["body_html"]))
        return "\n".join(parts)

    if "body_md" in input_data:
        parts.append(_md_to_html(str(input_data["body_md"])))
        return "\n".join(parts)

    rows = _coerce_rows_to_table(input_data)
    if rows:
        parts.append(_rows_to_table(rows))
        return "\n".join(parts)

    # Fallback: JSON dump
    parts.append(f"<pre><code>{_html_lib.escape(json.dumps(input_data, indent=2))}</code></pre>")
    return "\n".join(parts)


# ── Section emitters for the atv tier ─────��──────────────────────────────────


def _e(s: Any) -> str:
    """Shorthand for HTML-escape with str-coercion."""
    return _html_lib.escape(str(s)) if s is not None else ""


def _classes(*xs: str) -> str:
    return " ".join(x for x in xs if x)


def _emit_hero(s: dict[str, Any]) -> str:
    """`hero` section: eyebrow + h1 + sub + meta strip."""
    eyebrow = s.get("eyebrow", "")
    title = s.get("title", "")
    title_into = s.get("title_into", "")  # optional grayed-out continuation
    sub = s.get("sub", "")
    meta = s.get("meta", [])  # list of {label, value}

    title_html = _e(title)
    if title_into:
        title_html = f'{title_html} <span class="into">{_e(title_into)}</span>'

    meta_html = ""
    if meta:
        items = "".join(
            f'<div class="item">{_e(m.get("label", ""))} <span class="v">{_e(m.get("value", ""))}</span></div>'
            for m in meta if isinstance(m, dict)
        )
        meta_html = f'<div class="hero-meta">{items}</div>'

    eyebrow_html = (
        f'<div class="eyebrow"><span class="bar"></span>{_e(eyebrow)}</div>'
        if eyebrow else ""
    )
    sub_html = f'<p class="sub">{_e(sub)}</p>' if sub else ""

    return (
        f'<section class="hero">'
        f'{eyebrow_html}'
        f'<h1>{title_html}</h1>'
        f'{sub_html}'
        f'{meta_html}'
        f'</section>'
    )


def _emit_section(s: dict[str, Any]) -> str:
    """`sec` wrapper: numbered section head with eyebrow + h2 + lede + inner content."""
    num = s.get("num", "")
    eyebrow = s.get("eyebrow", "")
    title = s.get("title", "")
    aside = s.get("aside", "")
    lede = s.get("lede", "")
    zebra = s.get("zebra", False)
    tight = s.get("tight", False)
    inner_sections = s.get("body", [])  # list of nested sub-kinds

    sec_classes = _classes("sec", "zebra" if zebra else "", "tight" if tight else "")

    head_parts = []
    if num:     head_parts.append(f'<span class="num mono">{_e(num)}</span>')
    if eyebrow: head_parts.append(f'<span class="eyebrow">{_e(eyebrow)}</span>')
    if title:   head_parts.append(f'<h2>{_e(title)}</h2>')
    if aside:   head_parts.append(f'<span class="aside">{_e(aside)}</span>')

    head_html = f'<div class="sec-head">{"".join(head_parts)}</div>' if head_parts else ""
    lede_html = f'<p class="sec-lede">{_e(lede)}</p>' if lede else ""

    inner_html = ""
    if isinstance(inner_sections, list):
        for child in inner_sections:
            if not isinstance(child, dict):
                continue
            emitter = _SECTION_EMITTERS.get(child.get("kind", ""))
            if emitter:
                inner_html += emitter(child)

    return f'<section class="{sec_classes}">{head_html}{lede_html}{inner_html}</section>'


def _emit_stack_list(s: dict[str, Any]) -> str:
    """`stack-list`: three-column list (name+tag / why / fix). Rows: [{name, tag, tag_kind, why, fix}]."""
    rows = s.get("rows", [])
    row_html = []
    tag_class_map = {"shadcn": "stack-tag-shadcn", "tailwind": "stack-tag-tailwind", "typescript": "stack-tag-typescript"}
    for r in rows:
        if not isinstance(r, dict):
            continue
        name = r.get("name", "")
        tag = r.get("tag", "")
        tag_kind = r.get("tag_kind", "")
        why = r.get("why", "")
        fix = r.get("fix", "")
        tag_html = ""
        if tag:
            extra = tag_class_map.get(tag_kind, "")
            tag_html = f'<span class="stack-tag {extra}">{_e(tag)}</span>'
        row_html.append(
            f'<div class="stack-row">'
            f'<div class="stack-name"><span class="mono">{_e(name)}</span>{tag_html}</div>'
            f'<div class="stack-why">{why}</div>'  # allow inline html
            f'<div class="stack-fix muted">{fix}</div>'
            f'</div>'
        )
    return f'<div class="stack-list">{"".join(row_html)}</div>'


def _emit_dep_list(s: dict[str, Any]) -> str:
    """`dep-list`: four-column list (name+tag / role / why / version)."""
    rows = s.get("rows", [])
    row_html = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        name = r.get("name", "")
        tag = r.get("tag", "")  # required | transitive | (any)
        role = r.get("role", "")
        why = r.get("why", "")
        version = r.get("version", "")
        tag_class = "dep-tag-required" if tag == "required" else ("dep-tag-transitive" if tag == "transitive" else "")
        tag_html = f'<span class="dep-tag {tag_class}">{_e(tag)}</span>' if tag else ""
        row_html.append(
            f'<div class="dep-row">'
            f'<div class="dep-col-name"><span class="mono dep-name">{_e(name)}</span>{tag_html}</div>'
            f'<div class="dep-col-role">{_e(role)}</div>'
            f'<div class="dep-col-why">{why}</div>'
            f'<div class="dep-col-ver mono">{_e(version)}</div>'
            f'</div>'
        )
    return f'<div class="dep-list">{"".join(row_html)}</div>'


def _emit_q_list(s: dict[str, Any]) -> str:
    """`q-list`: numbered Q&A list. Rows: [{num, title, body}]."""
    rows = s.get("rows", [])
    row_html = []
    for i, r in enumerate(rows, start=1):
        if not isinstance(r, dict):
            continue
        num = r.get("num", f"{i:02d}")
        title = r.get("title", "")
        body = r.get("body", "")
        row_html.append(
            f'<div class="q-row">'
            f'<span class="q-num mono">{_e(num)}</span>'
            f'<div class="q-body"><h4>{_e(title)}</h4><p>{body}</p></div>'
            f'</div>'
        )
    return f'<div class="q-list">{"".join(row_html)}</div>'


def _emit_steps(s: dict[str, Any]) -> str:
    """`steps`: timeline of numbered steps. Rows: [{num, title, desc}]."""
    rows = s.get("rows", [])
    row_html = []
    for i, r in enumerate(rows, start=0):
        if not isinstance(r, dict):
            continue
        num = r.get("num", f"{i:02d}")
        title = r.get("title", "")
        desc = r.get("desc", "")
        row_html.append(
            f'<div class="step-row">'
            f'<span class="step-num mono">{_e(num)}</span>'
            f'<div class="step-body"><div class="step-title">{_e(title)}</div><div class="step-desc">{desc}</div></div>'
            f'</div>'
        )
    return f'<div class="steps">{"".join(row_html)}</div>'


def _emit_decision_card(s: dict[str, Any]) -> str:
    """`decision-card`: decision-first editorial panel.

    Fields: {kicker, title, body, items}. Use near the top of proposal-style
    artifacts so the requested decision is visible before the supporting detail.
    """
    kicker = s.get("kicker", "")
    title = s.get("title", "")
    body = s.get("body", "")
    items = s.get("items", [])

    kicker_html = f'<div class="decision-kicker">{_e(kicker)}</div>' if kicker else ""
    title_html = f"<h2>{_e(title)}</h2>" if title else ""
    body_html = f"<p>{body}</p>" if body else ""
    items_html = ""
    if items:
        items_html = '<div class="decision-items">' + "".join(
            f'<div class="decision-item">{item}</div>'
            for item in items
        ) + "</div>"
    return f'<section class="decision-card">{kicker_html}{title_html}{body_html}{items_html}</section>'


def _emit_option_cards(s: dict[str, Any]) -> str:
    """`option-cards`: side-by-side proposal options with a proposed state."""
    rows = s.get("rows", [])
    cards = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        label = r.get("label", "")
        title = r.get("title", "")
        body = r.get("body", "")
        verdict = r.get("verdict", "")
        proposed = bool(r.get("proposed", False))
        cls = "option-card proposed" if proposed else "option-card"
        badge = '<span class="option-badge">Proposed</span>' if proposed else ""
        verdict_html = f'<div class="option-verdict">{_e(verdict)}</div>' if verdict else ""
        cards.append(
            f'<article class="{cls}">'
            f'<div class="option-label"><span>{_e(label)}</span>{badge}</div>'
            f'<h3>{_e(title)}</h3>'
            f'<p>{_e(body)}</p>'
            f'{verdict_html}'
            f'</article>'
        )
    return f'<div class="option-grid">{"".join(cards)}</div>'


def _emit_file_tree(s: dict[str, Any]) -> str:
    """`file-tree`: structured repository/file tree with notes.

    Rows: [{path, note, depth, kind}]. Prefer this over code-shell for repo
    layouts so mobile renders as readable rows instead of tiny horizontal code.
    """
    rows = s.get("rows", [])
    row_html = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        path = r.get("path", "")
        note = r.get("note", "")
        kind = r.get("kind", "")
        try:
            depth = max(0, int(r.get("depth", 0)))
        except (TypeError, ValueError):
            depth = 0
        kind_html = f'<span class="file-tree-kind">{_e(kind)}</span>' if kind else ""
        row_html.append(
            f'<div class="file-tree-row">'
            f'<div class="file-tree-path" style="--depth:{depth}">{kind_html}{_e(path)}</div>'
            f'<div class="file-tree-note">{_e(note)}</div>'
            f'</div>'
        )
    return f'<div class="file-tree">{"".join(row_html)}</div>'


def _emit_code_shell(s: dict[str, Any]) -> str:
    """`code-shell`: macOS-style code block with traffic dots + language tag."""
    lang = s.get("lang", "")
    code = s.get("code", "")
    path = s.get("path", "")
    path_html = f'<div class="file-path">{_e(path)}</div>' if path else ""
    return (
        f'{path_html}'
        f'<div class="code-shell">'
        f'<div class="code-bar">'
        f'<span class="code-dots"><i style="background:#ff5f57"></i><i style="background:#febc2e"></i><i style="background:#28c840"></i></span>'
        f'<span class="code-lang">{_e(lang)}</span>'
        f'</div>'
        f'<pre class="code"><code>{_e(code)}</code></pre>'
        f'</div>'
    )


def _emit_color_strip(s: dict[str, Any]) -> str:
    """`color-strip`: grid of color swatches. Colors: [{hex, name, role}]."""
    colors = s.get("colors", [])
    cells = []
    for c in colors:
        if not isinstance(c, dict):
            continue
        hex_value = c.get("hex", "#000000")
        name = c.get("name", "")
        role = c.get("role", "")
        cells.append(
            f'<div class="color-cell">'
            f'<div class="color-swatch" style="background:{_e(hex_value)};"></div>'
            f'<div class="color-meta">'
            f'<span class="color-hex mono">{_e(hex_value)}</span>'
            f'<span class="color-name">{_e(name)}</span>'
            f'<span class="color-role">{_e(role)}</span>'
            f'</div>'
            f'</div>'
        )
    return f'<div class="color-strip">{"".join(cells)}</div>'


def _emit_fit_row(s: dict[str, Any]) -> str:
    """`fit-row`: pill list with leading status dots. Items: [{label, avoid?}]."""
    items = s.get("items", [])
    chip_html = []
    for it in items:
        if isinstance(it, dict):
            label = it.get("label", "")
            avoid = bool(it.get("avoid", False))
        else:
            label = str(it)
            avoid = False
        cls = "fit avoid" if avoid else "fit"
        chip_html.append(f'<span class="{cls}">{_e(label)}</span>')
    return f'<div class="fit-row">{"".join(chip_html)}</div>'


def _emit_anti(s: dict[str, Any]) -> str:
    """`anti`: anti-pattern block with DO NOT label and bullet list."""
    items = s.get("items", [])
    li = "".join(f'<li>{x}</li>' for x in items)
    return f'<div class="anti"><ul>{li}</ul></div>'


def _emit_checklist(s: dict[str, Any]) -> str:
    """`checklist`: single-column list with mono `·` markers."""
    items = s.get("items", [])
    rows = "".join(
        f'<div class="chk"><span class="chk-mark">·</span><span>{x}</span></div>'
        for x in items
    )
    return f'<div class="check-list">{rows}</div>'


def _emit_callout(s: dict[str, Any]) -> str:
    """`callout`: accent-tinted advisory block. Items: [...] (li bullets)."""
    title = s.get("title", "")
    items = s.get("items", [])
    body = s.get("body", "")
    title_html = f'<h4>{_e(title)}</h4>' if title else ""
    list_html = ""
    if items:
        list_html = "<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"
    body_html = f"<p>{body}</p>" if body else ""
    return f'<div class="callout">{title_html}{list_html}{body_html}</div>'


def _emit_subhead(s: dict[str, Any]) -> str:
    return f'<div class="subhead">{_e(s.get("text", ""))}</div>'


def _emit_props_table(s: dict[str, Any]) -> str:
    """`props-table`: classic prop/type/default/notes table."""
    headers = s.get("headers", ["Prop", "Type", "Default", "Notes"])
    if len(headers) < 4:
        headers = list(headers) + [""] * (4 - len(headers))
    rows = s.get("rows", [])
    th = "".join(f"<th>{_e(h)}</th>" for h in headers)
    tr = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        name = r.get("name", "")
        type_ = r.get("type", "")
        default = r.get("default", "")
        notes = r.get("notes", "")
        tr.append(
            f'<tr>'
            f'<td data-label="{_e(headers[0])}" class="mono prop-name">{_e(name)}</td>'
            f'<td data-label="{_e(headers[1])}"><span class="type-pill mono">{_e(type_)}</span></td>'
            f'<td data-label="{_e(headers[2])}" class="mono small muted">{_e(default)}</td>'
            f'<td data-label="{_e(headers[3])}" class="muted">{notes}</td>'
            f'</tr>'
        )
    return f'<table class="props"><thead><tr>{th}</tr></thead><tbody>{"".join(tr)}</tbody></table>'


def _emit_status_table(s: dict[str, Any]) -> str:
    """`status-table`: typed table where the status column becomes a colored badge.

    Auto-detects a status column from headers matching status|state|result.
    Values like DONE / PASS get green badges, FAIL / ERROR red, IN_PROGRESS indigo, etc.
    Rows: list of dicts (column-name -> value).
    """
    rows = s.get("rows", [])
    if not rows or not isinstance(rows[0], dict):
        return ""
    headers = list(rows[0].keys())
    status_col = None
    for h in headers:
        if h.lower() in ("status", "state", "result"):
            status_col = h
            break

    th = "".join(f"<th>{_e(h)}</th>" for h in headers)
    tr = []
    for r in rows:
        cells = []
        for h in headers:
            v = str(r.get(h, ""))
            if h == status_col:
                badge_class = v.lower().replace("_", "-").replace(" ", "-")
                cells.append(f'<td data-label="{_e(h)}"><span class="badge {badge_class}">{_e(v)}</span></td>')
            else:
                cells.append(f'<td data-label="{_e(h)}">{_e(v)}</td>')
        tr.append(f'<tr>{"".join(cells)}</tr>')
    return f'<table class="props"><thead><tr>{th}</tr></thead><tbody>{"".join(tr)}</tbody></table>'


# Registry of section kinds → emitter functions
_SECTION_EMITTERS: dict[str, Any] = {
    "hero": _emit_hero,
    "sec": _emit_section,
    "stack-list": _emit_stack_list,
    "dep-list": _emit_dep_list,
    "q-list": _emit_q_list,
    "steps": _emit_steps,
    "decision-card": _emit_decision_card,
    "option-cards": _emit_option_cards,
    "file-tree": _emit_file_tree,
    "code-shell": _emit_code_shell,
    "color-strip": _emit_color_strip,
    "fit-row": _emit_fit_row,
    "anti": _emit_anti,
    "checklist": _emit_checklist,
    "callout": _emit_callout,
    "subhead": _emit_subhead,
    "props-table": _emit_props_table,
    "status-table": _emit_status_table,
}


def _md_to_html(md: str) -> str:
    """Markdown → HTML converter using ``re`` only (no runtime deps).

    Supports the subset of GitHub-Flavored Markdown needed to render the
    repo's own docs (README, CHANGELOG, CONTRIBUTING, etc.):

    * Headings ``#`` … ``######``
    * ``**bold**``, ``*italic*``, `` `inline code` ``
    * ``[link](url)`` and ``![alt](url)`` images
    * Unordered (``-`` / ``*``) and ordered (``1.``) lists
    * Blockquotes (``> …``) with multi-line content
    * Horizontal rules (``---``, ``***``, ``___``)
    * Fenced code blocks with optional language tag (```` ```lang ````)
    * GFM tables (header row + ``|---|`` separator)
    * Bare http(s) URL auto-linking
    * Raw HTML passthrough (single lines starting with ``<`` and
      ``<!-- … -->`` comments are preserved verbatim)

    Output is wrapped in ``<div class="prose">`` so the atv tier's prose
    stylesheet can style it without colliding with section-based renders.
    """
    lines = md.split("\n")
    html_lines: list[str] = []
    state: dict[str, Any] = {
        "in_p": False, "in_ul": False, "in_ol": False,
        "in_bq": False, "_bq_kind": "",
    }

    def close_p() -> None:
        if state["in_p"]:
            html_lines.append("</p>")
            state["in_p"] = False

    def close_ul() -> None:
        if state["in_ul"]:
            html_lines.append("</ul>")
            state["in_ul"] = False

    def close_ol() -> None:
        if state["in_ol"]:
            html_lines.append("</ol>")
            state["in_ol"] = False

    def close_bq() -> None:
        if state["in_bq"]:
            if state.get("_bq_kind"):
                html_lines.append("</div></aside>")
                state["_bq_kind"] = ""  # type: ignore[assignment]
            else:
                html_lines.append("</blockquote>")
            state["in_bq"] = False

    def close_all() -> None:
        close_p(); close_ul(); close_ol(); close_bq()

    def inline(text: str) -> str:
        # Escape first so user content can't inject HTML; then re-introduce
        # the small set of markdown-derived tags. After escaping we restore
        # well-known HTML entity sequences (``&amp;mdash;`` → ``&mdash;``)
        # so authors can write ``&mdash;`` / ``&#8212;`` / ``&#x2014;``
        # directly in prose and have the browser render the actual glyph.
        # This is safe because the restored shape is strictly
        # ``&<named-entity>;`` or ``&#<digits>;`` or ``&#x<hex>;`` — none of
        # which can encode a tag, attribute, or script.
        #
        # Code spans must NOT have their entities restored — backticks mean
        # "show me the source as typed", which on GitHub means an author who
        # writes ``\u0060&mdash;\u0060`` sees the literal characters, not the
        # em-dash glyph. We park code spans behind opaque placeholders before
        # the entity restoration pass and put them back at the end.
        text = _html_lib.escape(text)
        # Extract code spans first (operating on already-escaped text so the
        # captured content is the displayable source). Use a placeholder that
        # cannot collide with user content because ``\x00`` is escaped away.
        code_spans: list[str] = []

        def _stash_code(m: re.Match[str]) -> str:
            code_spans.append(m.group(1))
            return f"\x00CODE{len(code_spans) - 1}\x00"

        text = re.sub(r"`([^`]+)`", _stash_code, text)
        # Now restore HTML entities outside code spans.
        text = re.sub(
            r"&amp;(#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);",
            r"&\1;",
            text,
        )
        # Images before links (both use ``[ … ](…)`` shape).
        text = re.sub(
            r"!\[([^\]]*)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)",
            r'<img alt="\1" src="\2" loading="lazy" />',
            text,
        )
        text = re.sub(
            r"\[([^\]]+)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)",
            r'<a href="\2">\1</a>',
            text,
        )
        # Bold then italic so ``**foo**`` doesn't get eaten by the italic rule.
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"__(.+?)__", r"<strong>\1</strong>", text)
        text = re.sub(r"(?<!\*)\*([^*\n]+?)\*(?!\*)", r"<em>\1</em>", text)
        # Underscore italics — require word boundaries so we don't mangle
        # snake_case identifiers like ``opencode_config``.
        text = re.sub(r"(?<![\w_])_([^_\n]+?)_(?![\w_])", r"<em>\1</em>", text)
        # Bare URL auto-link (skip ones already inside an ``href``).
        text = re.sub(
            r'(?<!href=")(?<!\()(?<!\[)(?<!src=")(https?://[^\s<>"\']+)',
            r'<a href="\1">\1</a>',
            text,
        )
        # Restore code spans last so their literal contents (including any
        # ``&amp;mdash;`` source) are preserved as the author typed them.
        if code_spans:
            def _unstash(m: re.Match[str]) -> str:
                return f"<code>{code_spans[int(m.group(1))]}</code>"

            text = re.sub(r"\x00CODE(\d+)\x00", _unstash, text)
        return text

    i = 0
    n = len(lines)
    table_sep_re = re.compile(
        r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$"
    )

    while i < n:
        line = lines[i]

        # Fenced code block (```lang … ```)
        fence = re.match(r"^```(\w*)\s*$", line)
        if fence:
            close_all()
            lang = fence.group(1) or ""
            i += 1
            code_lines: list[str] = []
            while i < n and not re.match(r"^```\s*$", lines[i]):
                code_lines.append(lines[i])
                i += 1
            i += 1  # skip closing fence (if present)
            code_html = _html_lib.escape("\n".join(code_lines))
            lang_attr = f' data-lang="{_html_lib.escape(lang)}"' if lang else ""
            html_lines.append(
                f'<pre class="code-block"{lang_attr}><code>{code_html}</code></pre>'
            )
            continue

        # GFM table — header row immediately followed by ``|---|`` separator.
        if "|" in line and i + 1 < n and table_sep_re.match(lines[i + 1]):
            close_all()
            headers = [h.strip() for h in line.strip().strip("|").split("|")]
            html_lines.append('<table class="md">')
            html_lines.append("<thead><tr>")
            for h in headers:
                html_lines.append(f"<th>{inline(h)}</th>")
            html_lines.append("</tr></thead>")
            i += 2  # skip header and separator
            html_lines.append("<tbody>")
            while i < n and "|" in lines[i] and lines[i].strip():
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                html_lines.append("<tr>")
                for idx, c in enumerate(cells):
                    label = headers[idx] if idx < len(headers) else ""
                    html_lines.append(
                        f'<td data-label="{_html_lib.escape(label)}">{inline(c)}</td>'
                    )
                html_lines.append("</tr>")
                i += 1
            html_lines.append("</tbody></table>")
            continue

        # Horizontal rule (---, ***, ___, optionally spaced).
        if re.match(r"^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$", line):
            close_all()
            html_lines.append("<hr />")
            i += 1
            continue

        # ATX headings ``# `` … ``###### ``
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            close_all()
            level = len(heading.group(1))
            html_lines.append(
                f"<h{level}>{inline(heading.group(2))}</h{level}>"
            )
            i += 1
            continue

        # Blockquote (``> …``), possibly with empty ``>`` line as separator.
        # GFM alert syntax (``> [!NOTE]`` etc.) renders as a typed callout
        # panel instead of a plain blockquote.
        bq = re.match(r"^>\s?(.*)$", line)
        if bq:
            close_p(); close_ul(); close_ol()
            content = bq.group(1)
            alert_m = re.match(
                r"^\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$",
                content,
            )
            if alert_m and not state["in_bq"]:
                kind = alert_m.group(1).lower()
                rest = alert_m.group(2).strip()
                html_lines.append(
                    f'<aside class="callout callout-{kind}">'
                    f'<div class="callout-label">{kind.upper()}</div>'
                    f'<div class="callout-body">'
                )
                state["in_bq"] = True
                state["_bq_kind"] = kind  # type: ignore[assignment]
                if rest:
                    html_lines.append(inline(rest) + "<br />")
                i += 1
                continue
            if not state["in_bq"]:
                html_lines.append("<blockquote>")
                state["in_bq"] = True
            if content.strip():
                html_lines.append(inline(content) + "<br />")
            else:
                html_lines.append("<br />")
            i += 1
            continue

        # Unordered list
        ul = re.match(r"^[-*+]\s+(.+)$", line)
        if ul:
            close_p(); close_ol(); close_bq()
            if not state["in_ul"]:
                html_lines.append("<ul>")
                state["in_ul"] = True
            html_lines.append(f"<li>{inline(ul.group(1))}</li>")
            i += 1
            continue

        # Ordered list
        ol = re.match(r"^\d+\.\s+(.+)$", line)
        if ol:
            close_p(); close_ul(); close_bq()
            if not state["in_ol"]:
                html_lines.append("<ol>")
                state["in_ol"] = True
            html_lines.append(f"<li>{inline(ol.group(1))}</li>")
            i += 1
            continue

        # Raw HTML comment — preserve verbatim and consume until ``-->``.
        if line.lstrip().startswith("<!--"):
            close_all()
            buf = [line]
            while "-->" not in line and i + 1 < n:
                i += 1
                line = lines[i]
                buf.append(line)
            html_lines.extend(buf)
            i += 1
            continue

        # Raw HTML line (preserve as-is — caller-trusted markdown).
        if re.match(r"^\s*<[a-zA-Z!/]", line):
            close_all()
            html_lines.append(line)
            i += 1
            continue

        # Blank line → close any open block.
        if line.strip() == "":
            close_all()
            i += 1
            continue

        # Default: paragraph continuation. Blockquote takes precedence so it
        # absorbs multi-line content.
        if state["in_bq"]:
            html_lines.append(inline(line) + " ")
            i += 1
            continue
        if not state["in_p"]:
            html_lines.append("<p>")
            state["in_p"] = True
        html_lines.append(inline(line))
        i += 1

    close_all()
    return '<div class="prose">\n' + "\n".join(html_lines) + "\n</div>"


def _coerce_rows_to_table(input_data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return table rows for both documented row input shapes.

    Supported:
    - {"rows": [{"item": "paperboard", "status": "ok"}]}
    - {"columns": ["item", "status"], "rows": [["paperboard", "ok"]]}

    The second shape is the README quick-start shape. Without this coercion, the
    renderer falls through to a JSON dump, which is technically valid HTML but
    not what a user expects after piping a tiny table-shaped object.
    """
    rows = input_data.get("rows")
    if not rows or not isinstance(rows, list):
        return []

    if isinstance(rows[0], dict):
        return [row for row in rows if isinstance(row, dict)]

    columns = input_data.get("columns")
    if not isinstance(columns, list):
        return []

    normalized_headers = [str(column) for column in columns]
    if not normalized_headers:
        return []

    sequence_rows = [
        list(row) for row in rows
        if isinstance(row, (list, tuple))
    ]
    if not sequence_rows:
        return []

    max_width = max([len(normalized_headers), *(len(row) for row in sequence_rows)])
    headers = normalized_headers + [
        f"column_{idx + 1}" for idx in range(len(normalized_headers), max_width)
    ]

    table_rows: list[dict[str, Any]] = []
    for row in sequence_rows:
        table_rows.append({
            header: row[idx] if idx < len(row) else ""
            for idx, header in enumerate(headers)
        })
    return table_rows


def _rows_to_table(rows: list[dict[str, Any]]) -> str:
    """Render a list of dicts as an HTML table with thead/tbody."""
    headers = list(rows[0].keys())
    th_cells = "".join(f"<th>{_html_lib.escape(str(h))}</th>" for h in headers)
    thead = f"<thead><tr>{th_cells}</tr></thead>"
    tbody_rows: list[str] = []
    for row in rows:
        td_cells = "".join(
            f"<td>{_html_lib.escape(str(row.get(h, '')))}</td>" for h in headers
        )
        tbody_rows.append(f"<tr>{td_cells}</tr>")
    tbody = f"<tbody>{''.join(tbody_rows)}</tbody>"
    return f"<table>{thead}{tbody}</table>"


def _flatten_tailwind(export_dict: dict[str, Any]) -> dict[str, str]:
    """Flatten a Tailwind config dict into ``--color-primary-500`` style keys.

    Accepts both shapes the @google/design.md CLI may emit:
      1. Flat:   {"colors": {...}, "fontFamily": {...}, ...}
      2. Nested: {"theme": {"extend": {"colors": {...}, ...}}}   ← Tailwind v3 config

    The nested form is what `design.md export --format tailwind` produces today;
    the flat form is preserved for forward compatibility and unit-test fixtures.
    """
    # Unwrap theme.extend wrapper if present (Tailwind v3 config shape).
    theme = export_dict.get("theme")
    if isinstance(theme, dict):
        extend = theme.get("extend")
        if isinstance(extend, dict):
            export_dict = extend

    # ── Unknown-shape guard ───────────────────────────────────────────────────
    # Fire if neither the theme.extend wrapper was found nor a top-level
    # "colors" key is present — likely a future @google/design.md schema change.
    if theme is None and "colors" not in export_dict:
        warnings.warn(
            "atv-paperboard: _flatten_tailwind received unrecognized export shape"
            " (no 'theme.extend' wrapper and no top-level 'colors' key)."
            f" Got top-level keys: {list(export_dict.keys())}."
            " Token injection will fall back to empty."
            " This may indicate a @google/design.md schema change.",
            UserWarning,
            stacklevel=2,
        )

    flat: dict[str, str] = {}

    colors = export_dict.get("colors", {})
    for color_name, shades in colors.items():
        if isinstance(shades, dict):
            for shade, value in shades.items():
                if isinstance(value, str):
                    flat[f"--color-{color_name}-{shade}"] = value
                    # Also register without shade for direct references
                    if shade in ("DEFAULT", "500"):
                        flat[f"--color-{color_name}"] = value
        elif isinstance(shades, str):
            flat[f"--color-{color_name}"] = shades

    font_family = export_dict.get("fontFamily", {})
    for name, families in font_family.items():
        if isinstance(families, list):
            flat[f"--font-family-{name}"] = ", ".join(str(f) for f in families)
            if name in ("sans", "DEFAULT"):
                flat["--font-family"] = flat[f"--font-family-{name}"]
        elif isinstance(families, str):
            flat[f"--font-family-{name}"] = families

    font_size = export_dict.get("fontSize", {})
    for name, size in font_size.items():
        value = size[0] if isinstance(size, list | tuple) else size
        flat[f"--font-size-{name}"] = str(value)
        if name in ("base", "DEFAULT"):
            flat["--font-size"] = str(value)

    return flat


def _slugify(title: str) -> str:
    """Convert a title string to a URL/filename-safe slug."""
    slug = title.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug)
    slug = slug.strip("-")
    return slug or "artifact"


def _unique_slug(base: str, output_dir: Path) -> str:
    """Append a short hash suffix if ``base.html`` already exists."""
    candidate = base
    if not (output_dir / f"{candidate}.html").exists():
        return candidate
    suffix = hashlib.sha1(
        datetime.datetime.utcnow().isoformat().encode()
    ).hexdigest()[:6]
    return f"{base}-{suffix}"


def _serve_and_open(html_path: Path) -> None:
    """Start a loopback HTTP server and open the artifact in the browser.

    Skips opening if any of the following are true:
    - ``CLAUDE_CODE_REMOTE=true`` (remote Claude Code session)
    - ``GITHUB_ACTIONS=true`` (CI environment)
    - On Linux and neither ``DISPLAY`` nor ``WAYLAND_DISPLAY`` is set (headless)
    """
    env = os.environ
    if env.get("CLAUDE_CODE_REMOTE", "").lower() == "true":
        return
    if env.get("GITHUB_ACTIONS", "").lower() == "true":
        return
    if sys.platform.startswith("linux"):
        if not env.get("DISPLAY") and not env.get("WAYLAND_DISPLAY"):
            return

    html_path = html_path.resolve()
    serve_dir = html_path.parent

    class _Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, directory=str(serve_dir), **kwargs)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass  # silence access log in interactive use

    server = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/{html_path.name}"

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    webbrowser.open_new_tab(url)
