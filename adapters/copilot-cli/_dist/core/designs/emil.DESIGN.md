---
version: alpha
name: emil
description: Emil-inspired design-engineering style for PaperBoard artifacts. Crisp, interaction-aware, motion-literate, and built around invisible details that make static HTML feel intentional.
attribution:
  inspired_by: "Emil Kowalski's public design-engineering skill"
  not_affiliated_with: "Emil Kowalski"
  source_repo: "emilkowalski/skill"
  source_path: "skills/emil-design-eng/SKILL.md"
  source_commit: "ecf66bbd1fb33c25332b6b0e454d08049978284c"
  source_license: "No license file observed in source repository on 2026-05-18"
  redistributed_under: "Apache-2.0 for this original PaperBoard DESIGN.md"
  imported_at: "2026-05-18"
  notes: |
    Original PaperBoard design contract inspired by the public Emil design-engineering
    skill at https://emilkowal.ski/skill. This file intentionally does not vendor
    or copy the upstream skill body; it translates the high-level design-engineering
    direction into a PaperBoard style preset.
colors:
  primary: "#7C8CFF"
  secondary: "#6D5EF2"
  accent: "#F2C94C"
  background: "#090A0D"
  surface: "#111318"
  border: "#252A33"
  foreground: "#FAFAF7"
  muted: "#9AA2B1"
  danger: "#F97066"
  success: "#47D18C"
typography:
  body:
    fontFamily: "Inter, Geist, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: 15px
    fontWeight: 400
    lineHeight: 1.62
  heading:
    fontFamily: "Inter, Geist, -apple-system, BlinkMacSystemFont, Segoe UI, sans-serif"
    fontSize: 38px
    fontWeight: 540
    lineHeight: 1.08
    letterSpacing: -0.035em
  mono:
    fontFamily: "Geist Mono, JetBrains Mono, SF Mono, Menlo, Consolas, monospace"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 1.5
rounded:
  sm: 6px
  md: 12px
  lg: 16px
spacing:
  xs: 5px
  sm: 10px
  md: 20px
  lg: 32px
  xl: 72px
---

# Emil

An interaction-polish style for PaperBoard artifacts. Use it when the output is
about interface critique, design-engineering guidance, component behavior,
animation decisions, or UI implementation notes where craft is the point.

This is not a generic "make it pretty" skin. It is a contract for artifacts that
should feel precise, fast, and considered.

## Colors

The canvas is deep graphite, not pure black. Surfaces are low-contrast, borders
do the work, and accent color is reserved for the small moments that need focus.

- `{colors.background}` is the page canvas.
- `{colors.surface}` is the card, table, and code-shell fill.
- `{colors.border}` is the 1px hairline for structure.
- `{colors.foreground}` carries primary text.
- `{colors.muted}` carries metadata, captions, and secondary explanations.
- `{colors.primary}` marks interactive emphasis, focus, and selected states.
- `{colors.accent}` is a warm craft marker for review notes, timing rules, and
  "pay attention here" callouts.

## Typography

Use a clean sans stack for both headings and prose. This style should read like
a high-quality product engineering note, not a magazine spread. Tight headings,
comfortable body line-height, and mono labels make before/after critique easy to
scan.

## Motion contract

PaperBoard artifacts are static HTML, but the sidecar DESIGN.md still governs
how interactive examples and embedded snippets should be authored.

- Prefer transform and opacity for motion.
- Keep routine UI transitions under 300ms.
- Use custom easing curves for intentional movement.
- Do not animate keyboard-heavy actions.
- Gate hover effects behind fine-pointer hover media queries.
- Add reduced-motion handling for movement-heavy examples.
- Use subtle press feedback for buttons and pressable rows.
- Make anchored surfaces feel origin-aware; modals stay centered.

## Components

- Review tables should use direct before/after/why framing.
- Code blocks should expose the exact property, timing, and easing being
  recommended.
- Callouts should explain the purpose of a motion choice, not decorate the page.
- Lists should favor short, testable rules over vague taste language.
- Status dots are fine; large color fills are not.

## Don't

- Do not use `transition: all` in examples.
- Do not animate from nothing; use opacity plus a near-final transform.
- Do not use slow ease-in entrances for normal UI.
- Do not add bounce to serious product surfaces.
- Do not let decorative motion delay a task the user performs repeatedly.
