---
name: emil-design-eng
description: >
  PaperBoard adapter for Emil Kowalski-inspired design-engineering artifacts.
  Use when a user wants UI polish, component behavior, animation decisions, or
  interaction-review output rendered in the Emil style.
---

# emil-design-eng

This is the PaperBoard-local adapter for Emil Kowalski-inspired design
engineering output.

It does **not** vendor the upstream skill body. The upstream public skill lives
at https://emilkowal.ski/skill. PaperBoard exposes the corresponding artifact
preference as the `emil` style.

## Use this style when

- The user asks for UI polish, component critique, or design-engineering review.
- The output is a before/after table explaining interaction details.
- The artifact discusses animation timing, easing, hover behavior, press states,
  reduced motion, or perceived performance.
- The user explicitly asks for the Emil / Kowalski design style.

## How to render

Use the normal PaperBoard command with `--style emil`:

```bash
paperboard render --input <path> --style emil
```

Agent-facing examples:

```text
/paperboard path/to/ui-review.md --style emil
/paperboard path/to/animation-notes.json --style emil
```

## Guardrails

- Keep `paperboard` as the default if the user does not ask for Emil-style
  polish.
- Do not replace the upstream skill's full review workflow. This skill only
  selects the PaperBoard artifact style.
- Prefer concrete before/after/why critique over generic design language.
