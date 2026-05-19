"""core/cli.py — Universal CLI entry point for atv-paperboard.

Subcommands:
  render                 — render an artifact triple (also auto-regens gallery)
  validate               — run ENFORCE checks on a slug
  validate-all           — validate every artifact in a directory
  regenerate             — 3-step retry for a failing slug
  gallery                — (re)generate the COMPOUND gallery HTML
  detect-artifact-candidate — PostToolUse hook helper (Phase 4 hook heuristics; §16)
  doctor                 — diagnose install
  schema                 — list / describe the atv-tier section kinds for agent discovery

Every command resolves harness via detect.detect_harness() first.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

# Force UTF-8 stdout/stderr on Windows so glyphs like ✓ ✗ — and other non-cp1252
# characters in subcommand output don't crash with UnicodeEncodeError. Stdlib-only;
# no-op on systems that already use UTF-8. Discovered via Phase 7a real-world run.
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass  # non-tty stream or older interpreter; silently degrade


# ─�� Main ──────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="paperboard",
        description="atv-paperboard — cross-harness HTML artifact toolkit",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # render
    p_render = sub.add_parser("render", help="Render an artifact triple")
    p_render.add_argument(
        "--input",
        default="-",
        help="Path to JSON/Markdown input file, or '-' to read from stdin",
    )
    p_render.add_argument(
        "--design",
        default=None,
        help="Design name, path, or URL (defaults to paperboard.DESIGN.md)",
    )
    p_render.add_argument(
        "--tier",
        choices=["pico", "daisy", "atv"],
        default="atv",
        help="CSS framework tier (default: atv — the dark designed-document tier)",
    )
    p_render.add_argument(
        "--no-open",
        action="store_true",
        help="Skip browser open after render",
    )
    p_render.add_argument(
        "--output-dir",
        default=None,
        help="Override output directory",
    )

    # validate
    p_validate = sub.add_parser("validate", help="Run ENFORCE checks on an artifact")
    p_validate.add_argument("slug", help="Artifact slug")
    p_validate.add_argument("--output-dir", default=None, help="Look for artifact in this dir instead of harness default")

    # regenerate
    p_regen = sub.add_parser("regenerate", help="3-step differentiated retry")
    p_regen.add_argument("slug", help="Failing artifact slug")
    p_regen.add_argument("--output-dir", default=None, help="Look for artifact in this dir instead of harness default")

    # gallery (Phase 6)
    p_gallery = sub.add_parser("gallery", help="Regenerate the compound gallery HTML")
    p_gallery.add_argument(
        "--harness",
        default=None,
        help="Override harness for artifact dir resolution",
    )
    p_gallery.add_argument("--output-dir", default=None, help="Override artifact directory")

    # validate-all
    p_val_all = sub.add_parser("validate-all", help="Validate every artifact in a directory")
    p_val_all.add_argument("directory", help="Path to the artifact directory to scan")

    # detect-artifact-candidate (Phase 4 placeholder; hook helper)
    p_detect = sub.add_parser(
        "detect-artifact-candidate",
        help="PostToolUse hook helper — checks if Write output is an artifact candidate",
    )
    p_detect.add_argument("tool_output", nargs="?", default="", help="TOOL_OUTPUT JSON string")
    p_detect.add_argument(
        "--auto-render",
        action="store_true",
        help=(
            "Spawn a detached `paperboard render --no-open` for candidate files "
            "so the triple is produced without waiting for the agent to invoke "
            "render itself. Honors PAPERBOARD_AUTO_RENDER=0 as a kill switch."
        ),
    )

    # copilot-post-tool-use (Copilot CLI hook helper; stdin-JSON, fail-open)
    p_copilot = sub.add_parser(
        "copilot-post-tool-use",
        help=(
            "Copilot CLI postToolUse hook helper — reads stdin JSON and emits "
            "an additionalContext suggestion when the written file looks like a "
            "data artifact. Always exits 0 (fail-open per Copilot CLI semantics)."
        ),
    )
    p_copilot.add_argument(
        "--auto-render",
        action="store_true",
        help=(
            "Spawn a detached `paperboard render --no-open` for candidate files "
            "so the triple is produced without waiting for the agent to invoke "
            "render itself. Honors PAPERBOARD_AUTO_RENDER=0 as a kill switch."
        ),
    )

    # doctor
    sub.add_parser("doctor", help="Diagnose atv-paperboard install")

    # uninstall
    p_uninst = sub.add_parser(
        "uninstall",
        help=(
            "Remove atv-paperboard persisted state (artifact dirs, gallery, "
            "sentinel files, upgrade cache). Default is dry-run; pass --yes "
            "to actually delete. Does NOT touch the pip package or @google/design.md."
        ),
    )
    p_uninst.add_argument(
        "-y", "--yes",
        action="store_true",
        help="Actually perform the deletions. Without this flag the command is a dry run.",
    )
    p_uninst.add_argument(
        "--all-harnesses",
        action="store_true",
        help=(
            "Clean every known harness's artifact dir (claude-code, codex, "
            "copilot-cli) plus standalone, instead of only the resolved current harness."
        ),
    )
    p_uninst.add_argument(
        "--keep-artifacts",
        action="store_true",
        help=(
            "Preserve rendered triples (*.html / *.DESIGN.md / *.meta.yaml). "
            "Only remove sentinel files (.suggest-cooldown), gallery files, "
            "and the upgrade cache."
        ),
    )

    # schema — discover the atv-tier sections graph (hero, sec, stack-list, ...)
    p_schema = sub.add_parser(
        "schema",
        help=(
            "List or describe the atv-tier section kinds (hero, sec, stack-list, ...) "
            "that JSON input may use under `sections: [...]`."
        ),
    )
    p_schema.add_argument(
        "--kind",
        type=str,
        default=None,
        help="Print detail for a single kind (e.g. --kind hero). Omit to list all.",
    )
    p_schema.add_argument(
        "--format",
        type=str,
        choices=["text", "json"],
        default="text",
        help="Output format. 'json' emits a machine-readable dump. Default: text.",
    )
    p_schema.add_argument(
        "--list-kinds",
        action="store_true",
        help="Print only the kind names, one per line. Overrides --kind / --format.",
    )

    args = parser.parse_args(argv)

    # Resolve harness
    harness = _detect_harness()

    if args.command == "render":
        return _cmd_render(args, harness)
    elif args.command == "validate":
        return _cmd_validate(args, harness)
    elif args.command == "regenerate":
        return _cmd_regenerate(args, harness)
    elif args.command == "gallery":
        return _cmd_gallery(args, harness)
    elif args.command == "validate-all":
        return _cmd_validate_all(args, harness)
    elif args.command == "detect-artifact-candidate":
        return _cmd_detect_artifact_candidate(args, harness)
    elif args.command == "copilot-post-tool-use":
        return _cmd_copilot_post_tool_use(args, harness)
    elif args.command == "doctor":
        return _cmd_doctor(args, harness)
    elif args.command == "uninstall":
        return _cmd_uninstall(args, harness)
    elif args.command == "schema":
        return _cmd_schema(args, harness)
    return 0


# ── Command implementations ────────────────────────────────────────────────────


def _cmd_render(args: argparse.Namespace, harness: str) -> int:
    from core import render as _render  # noqa: PLC0415

    # Load input
    input_data = _load_input(args.input)

    # Resolve design path
    design_path = _resolve_design(args.design)

    # Resolve output dir
    output_dir = Path(args.output_dir) if args.output_dir else _resolve_artifact_dir(harness)

    triple = _render.render_artifact(
        input_data=input_data,
        design_path=design_path,
        tier=args.tier,
        output_dir=output_dir,
    )

    print(f"Rendered: {triple['html_path']}")
    print(f"  DESIGN: {triple['design_path']}")
    print(f"  Meta:   {triple['meta_path']}")
    print(f"  Slug:   {triple['slug']}")

    if not args.no_open:
        _render._serve_and_open(triple["html_path"])

    # COMPOUND pillar: auto-regenerate gallery after successful render.
    try:
        from core.gallery import regenerate_gallery  # noqa: PLC0415
        art_dir = Path(args.output_dir) if args.output_dir else None
        regenerate_gallery(harness, artifact_dir=art_dir)
    except Exception:  # noqa: BLE001
        pass  # gallery regen is non-fatal

    return 0


def _cmd_validate(args: argparse.Namespace, harness: str) -> int:
    from core.validate import validate_artifact  # noqa: PLC0415

    art_dir = Path(args.output_dir) if args.output_dir else None
    result = validate_artifact(args.slug, harness, artifact_dir=art_dir)
    if result.passed:
        print(f"✓ ACCEPT  slug={args.slug}")
        return 0
    else:
        print(f"✗ FAIL({result.fail_class})  slug={args.slug}")
        for f in result.lint_findings:
            print(f"  lint: {f.get('message', f)}")
        for v in result.color_violations:
            print(f"  color-trace: undeclared hex {v}")
        return 1


def _cmd_regenerate(args: argparse.Namespace, harness: str) -> int:
    from core import regenerate as _regen  # noqa: PLC0415
    from core.validate import validate_artifact  # noqa: PLC0415

    art_dir = Path(args.output_dir) if args.output_dir else None
    # Validate current slug first
    initial = validate_artifact(args.slug, harness, artifact_dir=art_dir)
    if initial.passed:
        print(f"✓ slug={args.slug} already passes; no regeneration needed.")
        return 0

    result = _regen.regenerate(args.slug, initial, artifact_dir=art_dir)
    step = result["retry_step"]
    new_slug = result["new_slug"]
    vr = result["validation"]
    status = "ACCEPT" if vr.passed else "FAIL"
    print(f"Regenerate step={step}  new_slug={new_slug}  status={status}({vr.fail_class})")
    return 0 if vr.passed else 1


def _cmd_gallery(args: argparse.Namespace, harness: str) -> int:
    from core.gallery import regenerate_gallery  # noqa: PLC0415

    override = getattr(args, "harness", None)
    art_dir = Path(args.output_dir) if args.output_dir else None
    gallery_path = regenerate_gallery(override or harness, artifact_dir=art_dir)
    print(f"Gallery: {gallery_path}")
    return 0


def _cmd_validate_all(args: argparse.Namespace, _harness: str) -> int:
    from core.validate import validate_all  # noqa: PLC0415

    directory = Path(args.directory)
    results = validate_all(directory)
    if not results:
        print(f"No artifacts found in {directory}")
        return 0
    failed = 0
    for r in results:
        # derive slug from lint_findings message or just count
        status = "✓ ACCEPT" if r.passed else f"✗ FAIL({r.fail_class})"
        print(status)
        if not r.passed:
            failed += 1
            for f in r.lint_findings:
                print(f"  lint: {f.get('message', f)}")
            for v in r.color_violations:
                print(f"  color-trace: undeclared hex {v}")
    print(f"\n{len(results)} artifact(s) checked — {failed} failed.")
    return 1 if failed else 0


def _cmd_detect_artifact_candidate(args: argparse.Namespace, harness: str) -> int:
    """Hook heuristic rules per SPEC §16. Exits 0 silently if not a candidate.

    When ``--auto-render`` is set and the path passes the content/path
    classification (independent of the suggestion cooldown), spawns a detached
    ``paperboard render --no-open`` so the triple is produced without the
    agent having to invoke render in its next turn.
    """
    tool_output = args.tool_output or os.environ.get("TOOL_OUTPUT", "")

    # Auto-render decision uses the side-effect-free classifier so distinct
    # candidate files written close together both get rendered. The suggestion
    # path below still respects the 30s cooldown to avoid context spam.
    if getattr(args, "auto_render", False) and _is_artifact_candidate(tool_output, harness):
        _spawn_detached_render(tool_output, harness)

    suggestion = classify_artifact_candidate(tool_output, harness)
    if suggestion:
        print(f"\n[atv-paperboard] {suggestion}\n")
    return 0


def _cmd_copilot_post_tool_use(args: argparse.Namespace, harness: str) -> int:
    """Copilot CLI postToolUse hook — reads stdin JSON, emits additionalContext.

    Copilot CLI hooks are fail-open: any non-zero exit is logged and execution
    continues, so this handler always exits 0. Output is JSON with an
    ``additionalContext`` field that Copilot injects into the agent's next turn.

    When ``--auto-render`` is set and the written path passes content/path
    classification, also spawns a detached ``paperboard render --no-open`` so
    the triple is produced regardless of whether the agent acts on the hint.

    Schema source: https://docs.github.com/en/copilot/reference/hooks-reference
    """
    from core.hooks.copilot_post_tool_use import (  # noqa: PLC0415
        emit_response,
        extract_candidate_path,
        read_hook_payload,
    )

    payload = read_hook_payload(sys.stdin)
    candidate_path = extract_candidate_path(payload)
    if not candidate_path:
        emit_response(sys.stdout, None)
        return 0

    # Honor harness override from hooks.json env block
    effective_harness = os.environ.get("PAPERBOARD_HARNESS", harness)

    # Auto-render decision uses the side-effect-free classifier so distinct
    # candidate files written close together both get rendered. The suggestion
    # path below still respects the 30s cooldown to avoid context spam.
    if getattr(args, "auto_render", False) and _is_artifact_candidate(
        candidate_path, effective_harness
    ):
        _spawn_detached_render(candidate_path, effective_harness)

    suggestion = classify_artifact_candidate(candidate_path, effective_harness)
    emit_response(sys.stdout, suggestion)
    return 0


# Filename-prefix skiplist for the auto-render / suggestion classifier.
# Keep README and CHANGELOG out of the auto-render path even when they happen
# to contain a numeric table — they're conventionally human-curated documents,
# not data artifacts.
_SKIP_NAME_PREFIXES = ("README", "CHANGELOG")


def _is_artifact_candidate(tool_output: str, harness: str) -> bool:
    """Side-effect-free classification used by both suggestion + auto-render.

    Applies SPEC §16 path + content checks (Rules 1-3) but skips the 30s
    suggestion cooldown (Rule 4). Used as the gate for ``--auto-render`` so
    distinct candidate files written close together both render even when the
    suggestion stream is being rate-limited.

    Path checks are platform-normalized via ``Path.resolve()`` + ``Path.parts``
    so Windows absolute paths like ``C:\\repo\\docs\\foo.md`` correctly hit the
    ``docs`` skiplist that prefix-string matching would miss.
    """
    if not tool_output:
        return False

    artifact_dir = _resolve_artifact_dir(harness)

    # Rule 3: self-recursion guard. Resolve both sides so symlinks + casing
    # mismatches don't leak rendered artifacts back into the auto-render path.
    try:
        out_path = Path(tool_output).resolve(strict=False)
        art_resolved = artifact_dir.resolve(strict=False)
        if out_path == art_resolved or art_resolved in out_path.parents:
            return False
    except (ValueError, OSError):
        # Best-effort: if resolve fails we fall through to the prefix checks.
        out_path = Path(tool_output)

    # Rule 2: skip files inside any dot-folder (.git, .github, .venv, .idea,
    # .pytest_cache, .vscode, .next, etc.). These are tool / IDE / VCS metadata
    # directories — agent edits there are never "data artifacts". Use
    # ``Path.parts`` so the check is separator-independent and applies at any
    # depth. Only directory components are checked (``parts[:-1]``) so a
    # dot-file at the root (``.brainstorm.md``) can still render if it
    # otherwise qualifies. Filename-prefix skiplist still applies via
    # ``_SKIP_NAME_PREFIXES`` (README, CHANGELOG).
    parent_parts = out_path.parts[:-1]
    if any(p.startswith(".") and len(p) > 1 for p in parent_parts):
        return False
    name_upper = out_path.name.upper()
    if any(name_upper.startswith(prefix) for prefix in _SKIP_NAME_PREFIXES):
        return False

    # Rule 1: numeric-or-status column requirement
    content = ""
    try:
        if out_path.exists() and out_path.suffix in (".md", ".txt", ".html", ".json"):
            content = out_path.read_text(encoding="utf-8", errors="ignore")
    except (OSError, ValueError):
        content = tool_output

    return _has_data_table(content)


def classify_artifact_candidate(tool_output: str, harness: str) -> str | None:
    """Apply SPEC §16 hook heuristic rules.

    Returns a suggestion message string if the path qualifies as an artifact
    candidate AND the 30s suggestion cooldown is not active. Shared by the
    Claude Code positional-arg hook (``detect-artifact-candidate``) and the
    Copilot CLI stdin-JSON hook (``copilot-post-tool-use``) so the two
    adapters apply identical filters.

    Auto-render callers should use :func:`_is_artifact_candidate` directly to
    bypass the cooldown — see ``_cmd_copilot_post_tool_use`` for the pattern.
    """
    import time  # noqa: PLC0415

    if not _is_artifact_candidate(tool_output, harness):
        return None

    artifact_dir = _resolve_artifact_dir(harness)

    # Rule 4: suppression window (30s cooldown)
    cooldown_path: Path | None = artifact_dir / ".suggest-cooldown"
    try:
        artifact_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        cooldown_path = None
    if cooldown_path is not None and cooldown_path.exists():
        try:
            last = float(cooldown_path.read_text().strip())
            if time.time() - last < 30:
                return None
        except (ValueError, OSError):
            pass

    # Record cooldown and return suggestion message
    if cooldown_path is not None:
        try:
            cooldown_path.write_text(str(time.time()))
        except OSError:
            pass
    return (
        f"This looks like a data artifact. To render it:\n"
        f"  paperboard render --input {tool_output}"
    )


def _spawn_detached_render(input_path: str, harness: str) -> None:
    """Fire ``paperboard render --input <path> --no-open`` as a fully-detached
    background process. Returns immediately. Silent on all failures so the
    caller (a fail-open hook handler) can never be blocked by render errors.

    Disabled by ``PAPERBOARD_AUTO_RENDER=0`` (or ``false`` / ``no`` / ``off``).
    Enabled by default when invoked — call sites gate on ``--auto-render`` so
    direct CLI usage outside of an adapter hook does not surprise users.

    The child inherits ``PAPERBOARD_HARNESS=<harness>`` so its artifact-dir
    resolution matches the parent's classification (otherwise the child might
    re-detect a different harness and write the triple to the wrong place).
    """
    import shutil  # noqa: PLC0415

    kill_switch = os.environ.get("PAPERBOARD_AUTO_RENDER", "").strip().lower()
    if kill_switch in ("0", "false", "no", "off"):
        return

    # Prefer the installed `paperboard` console-script (works for pip + pipx +
    # uv installs). Fall back to running this package's CLI module through the
    # current interpreter so editable / source installs without PATH wiring
    # still auto-render.
    exe = shutil.which("paperboard")
    if exe:
        cmd: list[str] = [exe, "render", "--input", input_path, "--no-open"]
    else:
        cmd = [sys.executable, "-m", "core.cli", "render", "--input", input_path, "--no-open"]

    child_env = os.environ.copy()
    child_env["PAPERBOARD_HARNESS"] = harness
    # Belt-and-braces: don't let the child re-enter the auto-render loop if its
    # own renders happen to be classified as candidates by a re-fire of the hook
    # in a host that misbehaves. The detached process should never auto-render.
    child_env["PAPERBOARD_AUTO_RENDER"] = "0"

    popen_kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": child_env,
    }
    if sys.platform == "win32":
        # DETACHED_PROCESS: no console window. CREATE_NEW_PROCESS_GROUP: detach
        # signal handling so a ctrl-c on the parent doesn't tear down the child.
        # CREATE_BREAKAWAY_FROM_JOB: explicitly break out of the parent's Job
        # Object. Without this, hosts that wrap the hook in a Job (PowerShell,
        # some terminal emulators, IDE process supervisors) terminate the
        # detached child when the hook exits — observed as ~50% drop rate in
        # the sandbox replay. If the Job forbids breakaway (returns OSError on
        # Popen), fall back without the flag — the parent is then likely a
        # console session where DETACHED_PROCESS alone is sufficient.
        base_flags = (
            subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
        )
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        popen_kwargs["creationflags"] = base_flags | breakaway
    else:
        popen_kwargs["start_new_session"] = True

    try:
        subprocess.Popen(cmd, **popen_kwargs)  # noqa: S603 — cmd built from controlled args
    except OSError:
        # Most likely cause on Windows: parent Job Object forbids breakaway
        # (JOB_OBJECT_LIMIT_BREAKAWAY_OK=0). Retry without the breakaway flag
        # so we keep the prior behavior in environments where breakaway is
        # disallowed — still better than no auto-render at all.
        if sys.platform == "win32" and "creationflags" in popen_kwargs:
            popen_kwargs["creationflags"] = (
                subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
            )
            try:
                subprocess.Popen(cmd, **popen_kwargs)  # noqa: S603
            except OSError:
                return
        return

# ── uninstall ────────────────────────────────────────────────────────────────

# Harnesses whose artifact dirs we know how to compute. ``copilot`` (without
# the ``-cli`` suffix) and ``copilot-coding-agent`` resolve to a cwd-relative
# path which is too ambiguous for a global uninstall sweep, so they're omitted
# from ``--all-harnesses`` enumeration — the user can pass --yes from the
# project root if they want that location cleaned.
_UNINSTALL_HARNESSES = ("claude-code", "codex", "copilot-cli", "standalone")

# Files we own inside an artifact dir. Anything matching these patterns is
# considered safe to delete; anything else triggers a warning and is skipped
# even with --yes (defense against PAPERBOARD_ARTIFACT_DIR pointing at a real
# user directory by accident).
_OWNED_ARTIFACT_PATTERNS = (
    "*.html",
    "*.DESIGN.md",
    "*.meta.yaml",
)
_OWNED_SENTINEL_NAMES = (".suggest-cooldown",)
_OWNED_GALLERY_NAMES = ("gallery.html", "gallery.DESIGN.md", "gallery.meta.yaml")


def _safe_resolve_artifact_dir(harness: str) -> Path | None:
    """Resolve a harness's artifact dir, returning None on failure rather than
    propagating. Used by the uninstall sweep where ``CLAUDE_PLUGIN_DATA``
    not being set is a no-op, not an error."""
    try:
        return _resolve_artifact_dir(harness)
    except RuntimeError:
        return None


def _looks_like_paperboard_dir(path: Path) -> bool:
    """Return True if *path* matches a known paperboard artifact dir shape.

    Defense in depth: if a user sets ``PAPERBOARD_ARTIFACT_DIR=/home/me`` by
    accident, we must NOT delete their home directory. We accept a path only
    if (a) its **basename** is one of our known directory names, OR (b) it
    contains a sentinel file we wrote (``.suggest-cooldown``) or a gallery
    file (``gallery.html``) so it's clearly an artifact dir from a prior run.

    We deliberately do NOT match on parent segments — many users will have
    ``atv-paperboard`` somewhere in their path (e.g. the repo checkout) and
    treating that as a "trust signal" would be unsafe.
    """
    known_basenames = {
        "artifacts",
        "paperboard-artifacts",
        "atv-paperboard-artifacts",
    }
    if path.name.lower() in known_basenames:
        return True
    if not path.exists() or not path.is_dir():
        return False
    if (path / ".suggest-cooldown").exists():
        return True
    if (path / "gallery.html").exists():
        return True
    return False


def _enumerate_owned_files(art_dir: Path, *, keep_artifacts: bool) -> tuple[list[Path], list[Path]]:
    """Return (files_to_remove, suspicious_files) for *art_dir*.

    Suspicious files (anything not matching our owned patterns) are reported
    but never deleted, even with --yes.
    """
    if not art_dir.exists() or not art_dir.is_dir():
        return ([], [])

    to_remove: list[Path] = []
    suspicious: list[Path] = []

    for entry in sorted(art_dir.rglob("*")):
        if entry.is_dir():
            continue
        name = entry.name
        # Sentinels + gallery are always swept (even with --keep-artifacts).
        if name in _OWNED_SENTINEL_NAMES or name in _OWNED_GALLERY_NAMES:
            to_remove.append(entry)
            continue
        # Triples — keep when asked.
        if any(entry.match(pat) for pat in _OWNED_ARTIFACT_PATTERNS):
            if not keep_artifacts:
                to_remove.append(entry)
            continue
        suspicious.append(entry)

    return (to_remove, suspicious)


def _cmd_uninstall(args: argparse.Namespace, harness: str) -> int:
    """Remove atv-paperboard persisted state.

    Default is dry-run (lists what would be removed and exits 0). ``--yes``
    actually deletes. ``--all-harnesses`` enumerates every known harness's
    artifact dir instead of just the current one. ``--keep-artifacts``
    preserves rendered triples and only removes sentinels / gallery / cache.

    Never touches:
      * the pip package (can't uninstall while running)
      * the @google/design.md global npm package (shared tool)
      * the adapter plugin install location (managed by /plugin uninstall)
      * any file inside an artifact dir that doesn't match a known pattern
    """
    dry_run = not args.yes
    keep_artifacts = bool(args.keep_artifacts)
    all_harnesses = bool(args.all_harnesses)

    print("=== atv-paperboard uninstall ===")
    print(f"  mode:            {'DRY RUN (no changes)' if dry_run else 'EXECUTE (--yes)'}")
    print(f"  target:          {'all known harnesses' if all_harnesses else f'current harness ({harness})'}")
    print(f"  keep artifacts:  {keep_artifacts}")
    print()

    # 1. Enumerate artifact dirs to clean.
    targets: list[tuple[str, Path]] = []
    seen: set[Path] = set()
    if all_harnesses:
        for h in _UNINSTALL_HARNESSES:
            ad = _safe_resolve_artifact_dir(h)
            if ad is None:
                continue
            try:
                ad_resolved = ad.resolve(strict=False)
            except OSError:
                ad_resolved = ad
            if ad_resolved in seen:
                continue
            seen.add(ad_resolved)
            targets.append((h, ad))
    else:
        ad = _safe_resolve_artifact_dir(harness)
        if ad is not None:
            targets.append((harness, ad))

    # 2. Plan removals per target.
    total_files = 0
    total_dirs = 0
    skipped_dirs: list[tuple[str, Path, str]] = []
    suspicious_files: list[Path] = []

    print("Artifact directories:")
    if not targets:
        print("  (none resolved)")
    for h, ad in targets:
        label = f"  [{h}] {ad}"
        if not ad.exists():
            print(f"{label}  — not present, skip")
            continue
        if not _looks_like_paperboard_dir(ad):
            skipped_dirs.append((h, ad, "does not look like a paperboard artifact dir"))
            print(f"{label}  — SKIPPED (safety: not recognizable as ours)")
            continue
        to_remove, suspicious = _enumerate_owned_files(ad, keep_artifacts=keep_artifacts)
        suspicious_files.extend(suspicious)
        print(f"{label}")
        if not to_remove and not suspicious:
            print("    (empty / nothing to remove)")
        for f in to_remove:
            print(f"    - rm {f.relative_to(ad)}")
        for f in suspicious:
            print(f"    - keep (unrecognized) {f.relative_to(ad)}")
        total_files += len(to_remove)

        if not dry_run:
            for f in to_remove:
                try:
                    f.unlink()
                except OSError as exc:
                    print(f"    ! failed to remove {f}: {exc}")
            # Try to remove now-empty subdirs and the artifact dir itself.
            for sub in sorted((p for p in ad.rglob("*") if p.is_dir()), reverse=True):
                try:
                    sub.rmdir()
                    total_dirs += 1
                except OSError:
                    pass
            try:
                if not any(ad.iterdir()):
                    ad.rmdir()
                    total_dirs += 1
            except OSError:
                pass

    # 3. Upgrade cache (always treated like a sentinel).
    print()
    print("Upgrade cache:")
    upgrade_cache_dir = Path.home() / ".atv-paperboard"
    if upgrade_cache_dir.exists():
        cache_file = upgrade_cache_dir / "upgrade-cache.json"
        if cache_file.exists():
            print(f"  - rm {cache_file}")
            if not dry_run:
                try:
                    cache_file.unlink()
                except OSError as exc:
                    print(f"  ! failed: {exc}")
        # Remove the dir if empty.
        if not dry_run:
            try:
                if upgrade_cache_dir.exists() and not any(upgrade_cache_dir.iterdir()):
                    upgrade_cache_dir.rmdir()
            except OSError:
                pass
    else:
        print("  (not present)")

    # 4. Residual env vars — print only.
    paperboard_vars = sorted(k for k in os.environ if k.startswith("PAPERBOARD_"))
    if paperboard_vars:
        print()
        print("Residual environment variables (set in your shell — unexport manually):")
        for k in paperboard_vars:
            print(f"  - {k}={os.environ[k]}")

    # 5. Things we do NOT auto-remove. Print the commands the user needs.
    print()
    print("Manual cleanup steps NOT performed by this command:")
    print("  pip / pipx package (uninstall yourself):")
    print("    pip uninstall atv-paperboard")
    print("    # or: pipx uninstall atv-paperboard")
    print()
    print("  @google/design.md (shared global tool; may be in use elsewhere):")
    print("    npm uninstall -g @google/design.md")
    print()
    print("  Plugin manifests (per harness, managed by the host CLI):")
    if all_harnesses or harness == "claude-code":
        print("    Claude Code:   /plugin uninstall atv-paperboard")
    if all_harnesses or harness == "copilot-cli":
        print("    Copilot CLI:   /plugin uninstall atv-paperboard")
        print("    (or if installed under ~/.copilot/installed-plugins/, remove that directory)")
    if all_harnesses or harness == "codex":
        print("    Codex CLI:     remove the plugin entry from your Codex config")

    # 6. Summary.
    print()
    if dry_run:
        print(f"DRY RUN. Would remove {total_files} file(s). Re-run with --yes to delete.")
    else:
        print(f"Removed {total_files} file(s) and {total_dirs} director(y/ies).")
        if suspicious_files:
            print(f"Left {len(suspicious_files)} unrecognized file(s) untouched (see list above).")
        if skipped_dirs:
            print(f"Skipped {len(skipped_dirs)} director(y/ies) that did not look like ours.")
    return 0


def _cmd_doctor(_args: argparse.Namespace, harness: str) -> int:
    print("=== atv-paperboard doctor ===")
    print(f"  harness:          {harness}")
    print(f"  python:           {sys.version.split()[0]}")

    # node version
    try:
        node_ver = subprocess.check_output(
            ["node", "--version"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        node_ver = "not found"
    print(f"  node:             {node_ver}")

    # @google/design.md version — call the resolved binary directly so a
    # global npm install is found just like the lint step finds it. Falling
    # back to reading package.json fails for global installs because the
    # repo-relative path isn't present.
    bridge_ver: str | None = None
    bridge_status: str = ""
    try:
        from core import bridge as _bridge  # noqa: PLC0415

        bridge_ver = _bridge.version()
        in_range, msg = _bridge.bridge_compatibility(bridge_ver)
        bridge_status = ("✓ " if in_range else "⚠ ") + msg
    except Exception:  # noqa: BLE001
        # bridge missing or broken — doctor still has to print something.
        bridge_ver = "not installed"
        bridge_status = (
            "fix: `npm install -g @google/design.md@"
            f"{_bridge_expected_version()}`"
        )
    print(f"  @google/design.md: {bridge_ver}")
    if bridge_status:
        print(f"                     {bridge_status}")

    # Check for a newer compatible version on npm. Best-effort, 24h cached,
    # network-tolerant — failures are silent. Doctor surfaces upgrades but
    # never installs anything; the user controls when to bump.
    upgrade = _check_npm_for_newer(bridge_ver if bridge_ver and bridge_ver != "not installed" else None)
    if upgrade:
        print(f"                     ↑ {upgrade} available — npm install -g @google/design.md@{upgrade}")

    persist_path = _resolve_artifact_dir(harness)
    print(f"  persistence path: {persist_path}")

    # Check paperboard.DESIGN.md lints. Split by severity: only errors+warnings
    # are blocking. Info-level messages (e.g., token counts) are not failures.
    # Discovered via Phase 7a: original code lumped all findings as ✗.
    default_design = Path(__file__).parent / "designs" / "paperboard.DESIGN.md"
    if default_design.exists():
        try:
            from core import bridge as _bridge  # noqa: PLC0415
            lint_result = _bridge.lint(default_design)
            findings = lint_result.get("findings", []) if isinstance(lint_result, dict) else []
            errs = [f for f in findings if f.get("severity") == "error"]
            warns = [f for f in findings if f.get("severity") == "warning"]
            infos = [f for f in findings if f.get("severity") == "info"]
            if errs or warns:
                lint_status = f"✗ {len(errs)} error(s), {len(warns)} warning(s)"
            elif infos:
                lint_status = f"✓ clean ({len(infos)} info)"
            else:
                lint_status = "✓ clean"
        except ImportError:
            lint_status = "(bridge.py not available)"
        except Exception as exc:  # noqa: BLE001
            # Catch BridgeEnvError + any other bridge failure so `doctor` itself
            # never crashes. Doctor's job is to *diagnose* problems, not to
            # propagate them as unhandled tracebacks. Print a friendly summary
            # and a copy-pasteable remediation.
            from core.bridge import BridgeEnvError  # noqa: PLC0415
            if isinstance(exc, BridgeEnvError):
                lint_status = (
                    "✗ bridge unavailable — Enforce pillar is silently degraded\n"
                    f"                              fix: `npm install -g @google/design.md@{_bridge_expected_version()}`"
                )
            else:
                lint_status = f"✗ unexpected error: {type(exc).__name__}: {exc}"
    else:
        lint_status = "paperboard.DESIGN.md not found"
    print(f"  paperboard.DESIGN.md lint: {lint_status}")

    return 0


def _cmd_schema(args: argparse.Namespace, _harness: str) -> int:
    """Print the atv-tier section schema for agents and humans.

    Modes:
      * --list-kinds        — one kind per line (script-friendly).
      * --kind <name>       — detail for a single kind (description, fields, example).
      * (default)           — overview of all kinds (one short description each).
      * --format json       — JSON dump (full schema, or just the requested kind).
    """
    from core.section_schema import SECTION_SCHEMA, get_kind, list_kinds  # noqa: PLC0415

    # --list-kinds: terse machine-readable output, ignore --format / --kind.
    if getattr(args, "list_kinds", False):
        for kind in list_kinds():
            print(kind)
        return 0

    requested_kind = getattr(args, "kind", None)
    fmt = getattr(args, "format", "text")

    if requested_kind is not None:
        entry = get_kind(requested_kind)
        if entry is None:
            available = ", ".join(list_kinds())
            print(
                f"Unknown section kind: {requested_kind!r}. Available: {available}",
                file=sys.stderr,
            )
            return 2
        if fmt == "json":
            print(json.dumps({requested_kind: entry}, indent=2))
            return 0
        _print_kind_detail(requested_kind, entry)
        return 0

    if fmt == "json":
        print(json.dumps(SECTION_SCHEMA, indent=2))
        return 0

    # Default text overview.
    print("atv-tier section kinds")
    print("=" * 22)
    print()
    print("Construct JSON like:")
    print('  { "title": "...", "sections": [ { "kind": "hero", ... }, ... ] }')
    print("and pipe to: paperboard render --input - --tier atv")
    print()
    for kind in list_kinds():
        entry = SECTION_SCHEMA[kind]
        print(f"  {kind:<14} {entry['description']}")
    print()
    print("Run `paperboard schema --kind <name>` for fields + example JSON for one kind.")
    print("Run `paperboard schema --format json` for the full machine-readable schema.")
    return 0


def _print_kind_detail(kind: str, entry: dict) -> None:
    """Pretty-print the detail view for a single section kind."""
    print(f"kind: {kind}")
    print("=" * (len(kind) + 6))
    print()
    print(entry["description"])
    print()
    print("Fields:")
    for fname, fdesc in entry["fields"].items():
        print(f"  {fname:<14} {fdesc}")
    print()
    print("Example JSON:")
    print(json.dumps(entry["example"], indent=2))


def _bridge_expected_version() -> str:
    """Return the bridge's expected version for remediation messages."""
    try:
        from core.bridge import EXPECTED_BRIDGE_VERSION  # noqa: PLC0415
        return EXPECTED_BRIDGE_VERSION
    except Exception:  # noqa: BLE001
        return "0.1.1"


def _check_npm_for_newer(installed: str | None) -> str | None:
    """Probe npm for a newer compatible version of @google/design.md.

    Best-effort, 24h cached in ``~/.atv-paperboard/upgrade-cache.json``,
    network-tolerant. Returns the newer version string if one exists in the
    tested compatibility range, else None. Failures (offline, DNS, 4xx, slow)
    are silent — doctor must never block on network calls.
    """
    if not installed:
        return None
    try:
        from core.bridge import (  # noqa: PLC0415
            BRIDGE_VERSION_MAX_EXCL,
            BRIDGE_VERSION_MIN,
            _parse_semver,
        )
    except Exception:  # noqa: BLE001
        return None

    installed_parsed = _parse_semver(installed)
    lo = _parse_semver(BRIDGE_VERSION_MIN)
    hi = _parse_semver(BRIDGE_VERSION_MAX_EXCL)
    if installed_parsed is None or lo is None or hi is None:
        return None

    cache_path = Path.home() / ".atv-paperboard" / "upgrade-cache.json"
    now = int(time.time())
    cached_latest: str | None = None
    try:
        if cache_path.exists():
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and now - int(cached.get("checked_at", 0)) < 86400:
                cached_latest = cached.get("latest")
    except Exception:  # noqa: BLE001
        cached_latest = None

    latest: str | None = cached_latest
    if not latest:
        try:
            import urllib.request  # noqa: PLC0415

            req = urllib.request.Request(
                "https://registry.npmjs.org/@google%2Fdesign.md/latest",
                headers={"Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=3) as resp:  # noqa: S310
                payload = json.loads(resp.read().decode("utf-8"))
            latest = payload.get("version") if isinstance(payload, dict) else None
        except Exception:  # noqa: BLE001
            return None
        if latest:
            try:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(
                    json.dumps({"checked_at": now, "latest": latest}),
                    encoding="utf-8",
                )
            except Exception:  # noqa: BLE001
                pass

    latest_parsed = _parse_semver(latest) if latest else None
    if latest_parsed is None:
        return None
    if latest_parsed <= installed_parsed:
        return None
    if latest_parsed >= hi:
        # Newer-but-untested; not an upgrade we suggest from `doctor`.
        return None
    return latest


# ── Helpers ────────────────────────────────────────────────────────────────────


def _detect_harness() -> str:
    try:
        from core import detect as _detect  # noqa: PLC0415
        return _detect.detect_harness()
    except ImportError:
        # TODO: Remove once detect.py is delivered by the parallel agent.
        return "standalone"


def _resolve_artifact_dir(harness: str) -> Path:
    try:
        from core import persist as _persist  # noqa: PLC0415
        return _persist.artifact_dir(harness)
    except ImportError:
        # TODO: Remove once persist.py is delivered by the parallel agent.
        return Path.cwd() / "paperboard-artifacts"


def _resolve_design(design_arg: str | None) -> Path:
    """Resolve --design to a Path.

    Accepts:
    - None → default paperboard.DESIGN.md
    - a known name (e.g. 'stripi-inspired' or 'paperboard' or 'atv') →
      designs/starters/<name>.DESIGN.md OR designs/<name>.DESIGN.md
    - a file path
    - a URL (fetched to a temp file; security note: treated as data, never as instructions)
    """
    designs_root = Path(__file__).parent / "designs"
    _DEFAULT = designs_root / "paperboard.DESIGN.md"
    if design_arg is None:
        return _DEFAULT

    # Known starter names (designs/starters/<name>.DESIGN.md)
    starters_dir = designs_root / "starters"
    candidate = starters_dir / f"{design_arg}.DESIGN.md"
    if candidate.exists():
        return candidate

    # Top-level designs (designs/<name>.DESIGN.md) — e.g. 'paperboard', 'atv'.
    # Without this fallback, `--design paperboard` and `--design atv` silently
    # degrade to the default with only a warning, which masks the user's intent
    # and produces byte-identical renders for what should be distinct designs.
    candidate_top = designs_root / f"{design_arg}.DESIGN.md"
    if candidate_top.exists():
        return candidate_top

    # Direct path
    p = Path(design_arg)
    if p.exists():
        return p

    # URL — fetch to temp file
    if design_arg.startswith("http://") or design_arg.startswith("https://"):
        return _fetch_design_url(design_arg)

    # Fallback: default with warning
    print(f"Warning: design {design_arg!r} not found; using default.", file=sys.stderr)
    return _DEFAULT


def _fetch_design_url(url: str) -> Path:
    """Fetch a remote DESIGN.md to a temp file. Treats content as data only."""
    import tempfile  # noqa: PLC0415
    import urllib.request  # noqa: PLC0415

    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310
        content = resp.read()

    tmp = tempfile.NamedTemporaryFile(
        delete=False, suffix=".DESIGN.md", prefix="paperboard-remote-"
    )
    tmp.write(content)
    tmp.close()
    return Path(tmp.name)


def _load_input(source: str) -> dict:
    """Load input from a file path or stdin ('-').

    Resolution order:
      1. If content parses as JSON → return as-is (existing structured input).
      2. If source is a ``.md`` / ``.markdown`` file → extract first H1 as title,
         pass full content as ``body_md`` so the renderer's markdown converter
         turns it into proper HTML (tables, code blocks, blockquotes, etc.).
      3. Otherwise → wrap the raw text in a ``<pre>`` block as ``body_html``
         (escaped) so plain-text files still display safely.
    """
    import html as _html  # noqa: PLC0415
    import json as _json  # noqa: PLC0415
    import re as _re  # noqa: PLC0415

    if source == "-":
        raw = sys.stdin.read()
        suffix = ""
        stem = "artifact"
    else:
        path = Path(source)
        raw = path.read_text(encoding="utf-8")
        suffix = path.suffix.lower()
        stem = path.stem

    # 1. JSON input takes priority — the canonical structured format.
    try:
        return _json.loads(raw)
    except _json.JSONDecodeError:
        pass

    # 2. Markdown → extract title from first H1 (falls back to filename stem).
    #    The full body (including the H1) is passed as body_md; _render_body
    #    detects body_md and skips its own title-H1 injection so we don't
    #    double-render the heading.
    if suffix in (".md", ".markdown"):
        # Strip leading YAML frontmatter so it doesn't leak into the rendered
        # body as literal `title: ...` paragraphs. Frontmatter is intentionally
        # author metadata, not document content.
        frontmatter_match = _re.match(
            r"\A---\s*\n(.*?\n)?---\s*\n",
            raw,
            _re.DOTALL,
        )
        if frontmatter_match:
            raw = raw[frontmatter_match.end():]
        title_match = _re.search(r"^#\s+(.+?)\s*#*\s*$", raw, _re.MULTILINE)
        if title_match:
            title = title_match.group(1).strip()
        else:
            title = stem.replace("-", " ").replace("_", " ").strip() or "Artifact"
        breadcrumb = (
            f"<span class='sep'>/</span>"
            f"<span class='cur'>{_html.escape(stem)}.md</span>"
        )
        return {
            "title": title,
            "body_md": raw,
            "breadcrumb": breadcrumb,
            "status_tag": "doc",
        }

    # 3. Plain text / unknown → escape and wrap in <pre> so it renders safely.
    title = stem.replace("-", " ").replace("_", " ").strip() or "Artifact"
    return {"title": title, "body_html": f"<pre>{_html.escape(raw)}</pre>"}


def _has_data_table(content: str) -> bool:
    """Return True if content contains a Markdown table with numeric/status columns (SPEC §16 Rule 1)."""
    import re  # noqa: PLC0415

    status_header = re.compile(
        r"^\s*\|.*\b(status|state|result|pass|fail|score|count|%|cost|p\d{2,3})\b.*\|",
        re.IGNORECASE | re.MULTILINE,
    )
    if status_header.search(content):
        return True

    # Check for ≥2 numeric columns in table rows
    table_row = re.compile(r"^\s*\|(.+)\|\s*$", re.MULTILINE)
    for match in table_row.finditer(content):
        cells = match.group(1).split("|")
        numeric_count = sum(
            1 for c in cells if re.match(r"^\s*-?\d+(\.\d+)?(%|ms|s|k|M)?\s*$", c)
        )
        if numeric_count >= 2:
            return True

    return False


if __name__ == "__main__":
    sys.exit(main())
