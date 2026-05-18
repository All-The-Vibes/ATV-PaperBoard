"""Tests for the Option 3 auto-render behavior wired into the postToolUse hooks.

Auto-render fires a fully-detached ``paperboard render --no-open`` subprocess
when:

  1. the hook subcommand was invoked with ``--auto-render`` (set by the adapter
     ``hooks.json`` command strings, not by direct CLI use), AND
  2. the written path passes the side-effect-free
     :func:`core.cli._is_artifact_candidate` content+path classifier
     (independent of the 30s suggestion cooldown), AND
  3. the global kill switch ``PAPERBOARD_AUTO_RENDER`` is not set to a falsy
     value (``0``/``false``/``no``/``off``).

These tests mock ``subprocess.Popen`` so they never actually spawn render.
"""
from __future__ import annotations

import argparse
import io
import json
import sys
from unittest.mock import MagicMock, patch

import pytest

STATUS_DASHBOARD_MD = """# Status

| Service | Status | Errors |
|---------|--------|--------|
| API     | up     | 0      |
| DB      | up     | 2      |
| Cache   | down   | 17     |
"""


@pytest.fixture
def _no_real_popen(monkeypatch):
    """Replace ``subprocess.Popen`` with a recording mock for the duration of
    a test so the hook code path is exercised without ever forking a process.
    """
    mock_popen = MagicMock(name="Popen")
    # Patch the symbol on the cli module — ``_spawn_detached_render`` references
    # the module-level ``subprocess`` import, so we patch there.
    monkeypatch.setattr("core.cli.subprocess.Popen", mock_popen)
    return mock_popen


def _invoke_copilot_hook(
    payload: dict,
    tmp_path,
    monkeypatch,
    *,
    auto_render: bool,
) -> str:
    """Drive ``_cmd_copilot_post_tool_use`` end-to-end and return stdout."""
    from core.cli import _cmd_copilot_post_tool_use

    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    captured = io.StringIO()
    monkeypatch.setattr(sys, "stdout", captured)
    monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "out"))
    rc = _cmd_copilot_post_tool_use(
        argparse.Namespace(auto_render=auto_render), "copilot-cli"
    )
    assert rc == 0, "Copilot CLI hooks must always exit 0 (fail-open)"
    return captured.getvalue()


class TestAutoRenderGating:
    """The --auto-render flag opts a hook invocation into spawning render."""

    def test_spawn_called_when_flag_set_and_candidate(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """Status-dashboard markdown + --auto-render → exactly one Popen."""
        target = tmp_path / "report.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")
        payload = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(target)},
        }

        _invoke_copilot_hook(payload, tmp_path, monkeypatch, auto_render=True)

        assert _no_real_popen.call_count == 1, (
            f"expected one Popen for a candidate file; got {_no_real_popen.call_count}"
        )
        cmd = _no_real_popen.call_args.args[0]
        assert "render" in cmd
        assert "--no-open" in cmd
        assert "--input" in cmd
        assert str(target) in cmd

    def test_spawn_not_called_when_flag_absent(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """Same candidate file, no --auto-render → no Popen (existing behavior)."""
        target = tmp_path / "report.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")
        payload = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(target)},
        }

        _invoke_copilot_hook(payload, tmp_path, monkeypatch, auto_render=False)

        assert _no_real_popen.call_count == 0

    def test_kill_switch_env_var_disables_spawn(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """PAPERBOARD_AUTO_RENDER=0 hard-disables even with --auto-render."""
        target = tmp_path / "report.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")
        payload = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(target)},
        }
        monkeypatch.setenv("PAPERBOARD_AUTO_RENDER", "0")

        _invoke_copilot_hook(payload, tmp_path, monkeypatch, auto_render=True)

        assert _no_real_popen.call_count == 0

    @pytest.mark.parametrize("value", ["false", "FALSE", "no", "off"])
    def test_kill_switch_accepts_common_falsy_strings(
        self, value, monkeypatch, tmp_path, _no_real_popen
    ):
        target = tmp_path / "report.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")
        payload = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(target)},
        }
        monkeypatch.setenv("PAPERBOARD_AUTO_RENDER", value)

        _invoke_copilot_hook(payload, tmp_path, monkeypatch, auto_render=True)

        assert _no_real_popen.call_count == 0, (
            f"PAPERBOARD_AUTO_RENDER={value!r} should disable auto-render"
        )

    def test_spawn_not_called_for_non_candidate_readme(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """README.md is on the skiplist — auto-render must not fire."""
        target = tmp_path / "README.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")
        payload = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(target)},
        }

        _invoke_copilot_hook(payload, tmp_path, monkeypatch, auto_render=True)

        assert _no_real_popen.call_count == 0

    def test_spawn_not_called_for_path_under_artifact_dir(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """Self-recursion guard: a write under the artifact dir must not refire render."""
        artifact_dir = tmp_path / "out"
        artifact_dir.mkdir(parents=True)
        # File lives INSIDE the artifact dir — Rule 3 must reject.
        target = artifact_dir / "previously-rendered.html"
        target.write_text("<html/>", encoding="utf-8")
        payload = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(target)},
        }

        _invoke_copilot_hook(payload, tmp_path, monkeypatch, auto_render=True)

        assert _no_real_popen.call_count == 0


class TestAutoRenderDecoupledFromCooldown:
    """Auto-render must NOT inherit the 30s suggestion cooldown — distinct
    candidate files written close together both need to render.

    This is the bug the rubber-duck flagged when promoting the classifier from
    a suggestion heuristic to a side-effect gate.
    """

    def test_distinct_files_within_cooldown_both_render(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """File A primes cooldown; File B written 1s later must still auto-render."""
        file_a = tmp_path / "report-a.md"
        file_b = tmp_path / "report-b.md"
        for f in (file_a, file_b):
            f.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        payload_a = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(file_a)},
        }
        payload_b = {
            "sessionId": "abc",
            "cwd": str(tmp_path),
            "toolName": "create",
            "toolArgs": {"path": str(file_b)},
        }

        # First call primes the suggestion cooldown.
        _invoke_copilot_hook(payload_a, tmp_path, monkeypatch, auto_render=True)
        # Second call is well within the 30s window — suggestion would be
        # suppressed, but auto-render must still fire for a distinct file.
        _invoke_copilot_hook(payload_b, tmp_path, monkeypatch, auto_render=True)

        assert _no_real_popen.call_count == 2, (
            "auto-render must not inherit the suggestion cooldown — both distinct "
            f"candidate files should have rendered; got {_no_real_popen.call_count}"
        )


class TestDotFolderSkiplist:
    """Files under any dot-folder (.git, .github, .venv, .idea, etc.) must
    not auto-render; everything else (including ``docs/``) gets a shot."""

    def test_docs_folder_renders(self, tmp_path, monkeypatch):
        """``docs/`` is NOT a metadata folder — compound-engineering harnesses
        commonly drop plans, brainstorms, and status dashboards there. A
        file with a data table under docs/ must classify as a candidate."""
        from core.cli import _is_artifact_candidate

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "out"))
        docs = tmp_path / "docs"
        docs.mkdir()
        target = docs / "status.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        assert _is_artifact_candidate(str(target), "copilot-cli") is True

    def test_dotgithub_skipped(self, tmp_path, monkeypatch):
        """``.github/`` is a dot-folder — must skip."""
        from core.cli import _is_artifact_candidate

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "out"))
        gh = tmp_path / ".github"
        gh.mkdir()
        target = gh / "status.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        assert _is_artifact_candidate(str(target), "copilot-cli") is False

    def test_dotvenv_skipped(self, tmp_path, monkeypatch):
        """Generic dot-folder (.venv, .idea, .pytest_cache, ...) — must skip."""
        from core.cli import _is_artifact_candidate

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "out"))
        venv = tmp_path / ".venv" / "lib"
        venv.mkdir(parents=True)
        target = venv / "data.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        assert _is_artifact_candidate(str(target), "copilot-cli") is False

    def test_nested_dotfolder_at_any_depth_skipped(self, tmp_path, monkeypatch):
        """Dot-folder match applies at any depth, not just the root."""
        from core.cli import _is_artifact_candidate

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "out"))
        nested = tmp_path / "src" / ".cache" / "build"
        nested.mkdir(parents=True)
        target = nested / "status.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        assert _is_artifact_candidate(str(target), "copilot-cli") is False

    def test_dotfile_at_root_still_renders(self, tmp_path, monkeypatch):
        """A dot-FILE (not folder) at the root is not the target of this
        rule — let the data-table check decide. ``.brainstorm.md`` with a
        valid status table should still classify as a candidate."""
        from core.cli import _is_artifact_candidate

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "out"))
        target = tmp_path / ".brainstorm.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        assert _is_artifact_candidate(str(target), "copilot-cli") is True

    def test_folder_named_docs_subdir_renders(self, tmp_path, monkeypatch):
        """``my-docs-source/`` (literal name, not a dot-folder) → must render.
        Regression guard against substring-matching on ``docs``."""
        from core.cli import _is_artifact_candidate

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "out"))
        custom = tmp_path / "my-docs-source"
        custom.mkdir()
        target = custom / "plan.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        assert _is_artifact_candidate(str(target), "copilot-cli") is True


class TestSpawnHelperShape:
    """The detached-spawn helper sets the right Popen kwargs on each platform."""

    def test_detach_flags_on_current_platform(self, monkeypatch, tmp_path, _no_real_popen):
        from core.cli import _spawn_detached_render

        target = tmp_path / "anything.md"
        target.write_text("dummy", encoding="utf-8")

        _spawn_detached_render(str(target), "copilot-cli")

        assert _no_real_popen.call_count == 1
        kwargs = _no_real_popen.call_args.kwargs
        # Stdin / stdout / stderr must all be DEVNULL — anything else risks
        # the child blocking on a closed parent pipe and never exiting.
        assert kwargs["stdin"] != sys.stdin
        assert kwargs["stdout"] != sys.stdout
        assert kwargs["stderr"] != sys.stderr
        # Platform-specific detach
        if sys.platform == "win32":
            assert "creationflags" in kwargs
            # DETACHED_PROCESS = 0x00000008; NEW_PROCESS_GROUP = 0x00000200
            # CREATE_BREAKAWAY_FROM_JOB = 0x01000000 — required for hosts that
            # wrap the hook in a Job Object (PowerShell, IDE supervisors).
            assert kwargs["creationflags"] & 0x00000008  # DETACHED_PROCESS bit
            assert kwargs["creationflags"] & 0x00000200  # CREATE_NEW_PROCESS_GROUP
            assert kwargs["creationflags"] & 0x01000000  # CREATE_BREAKAWAY_FROM_JOB
        else:
            assert kwargs.get("start_new_session") is True

    def test_child_env_propagates_harness(self, monkeypatch, tmp_path, _no_real_popen):
        """Child must see PAPERBOARD_HARNESS so it resolves the same artifact dir."""
        from core.cli import _spawn_detached_render

        target = tmp_path / "anything.md"
        target.write_text("dummy", encoding="utf-8")

        _spawn_detached_render(str(target), "claude-code")

        env = _no_real_popen.call_args.kwargs["env"]
        assert env["PAPERBOARD_HARNESS"] == "claude-code"
        # Child auto-render must be hard-disabled to prevent recursive loops.
        assert env["PAPERBOARD_AUTO_RENDER"] == "0"

    def test_falls_back_to_sys_executable_when_paperboard_not_on_path(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """When `paperboard` is not on PATH, spawn via the current interpreter."""
        monkeypatch.setattr("shutil.which", lambda _name: None)

        from core.cli import _spawn_detached_render

        target = tmp_path / "anything.md"
        target.write_text("dummy", encoding="utf-8")

        _spawn_detached_render(str(target), "copilot-cli")

        cmd = _no_real_popen.call_args.args[0]
        assert cmd[0] == sys.executable
        assert cmd[1:4] == ["-m", "core.cli", "render"]

    def test_kill_switch_short_circuits_before_popen(
        self, monkeypatch, tmp_path, _no_real_popen
    ):
        """Kill switch must exit before Popen — not just before the inner OS call."""
        from core.cli import _spawn_detached_render

        monkeypatch.setenv("PAPERBOARD_AUTO_RENDER", "0")
        _spawn_detached_render(str(tmp_path / "x.md"), "copilot-cli")
        assert _no_real_popen.call_count == 0

    def test_oserror_during_popen_is_swallowed(self, monkeypatch, tmp_path):
        """Hook is fail-open — OSError from Popen must not propagate."""
        from core.cli import _spawn_detached_render

        def _boom(*_args, **_kwargs):
            raise OSError("simulated fork failure")

        monkeypatch.setattr("core.cli.subprocess.Popen", _boom)
        # Must not raise.
        _spawn_detached_render(str(tmp_path / "x.md"), "copilot-cli")

    @pytest.mark.skipif(sys.platform != "win32", reason="Windows-only fallback path")
    def test_breakaway_failure_retries_without_breakaway(self, monkeypatch, tmp_path):
        """If the parent Job forbids breakaway (Popen raises with the breakaway
        flag), the helper must retry once without that flag. Models the case
        observed in the sandbox replay where the parent Job was wrapping the
        hook process and silently terminating detached children.
        """
        from core.cli import _spawn_detached_render

        calls: list[int] = []
        BREAKAWAY = 0x01000000

        def _conditional_boom(_cmd, **kwargs):
            flags = kwargs.get("creationflags", 0)
            calls.append(flags)
            if flags & BREAKAWAY:
                raise OSError(5, "Access denied (job forbids breakaway)")
            # Second call without breakaway succeeds — return a stub.
            return MagicMock()

        monkeypatch.setattr("core.cli.subprocess.Popen", _conditional_boom)
        target = tmp_path / "x.md"
        target.write_text("dummy", encoding="utf-8")

        _spawn_detached_render(str(target), "copilot-cli")

        # First attempt: with breakaway. Second attempt: without.
        assert len(calls) == 2
        assert calls[0] & BREAKAWAY
        assert not (calls[1] & BREAKAWAY)
        # Both retries must still set the always-on detach flags.
        assert calls[1] & 0x00000008  # DETACHED_PROCESS
        assert calls[1] & 0x00000200  # CREATE_NEW_PROCESS_GROUP


class TestClaudeCodeAutoRender:
    """Same wiring on the Claude Code hook (positional-arg variant)."""

    def test_spawn_called_for_status_md(self, monkeypatch, tmp_path, _no_real_popen):
        from core.cli import _cmd_detect_artifact_candidate

        monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "out"))
        target = tmp_path / "status.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        args = argparse.Namespace(tool_output=str(target), auto_render=True)
        rc = _cmd_detect_artifact_candidate(args, "claude-code")
        assert rc == 0
        assert _no_real_popen.call_count == 1

    def test_spawn_not_called_without_flag(self, monkeypatch, tmp_path, _no_real_popen):
        from core.cli import _cmd_detect_artifact_candidate

        monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(tmp_path / "out"))
        target = tmp_path / "status.md"
        target.write_text(STATUS_DASHBOARD_MD, encoding="utf-8")

        # Existing callers use Namespace(tool_output=...) without auto_render —
        # getattr fallback must default to False.
        args = argparse.Namespace(tool_output=str(target))
        _cmd_detect_artifact_candidate(args, "claude-code")
        assert _no_real_popen.call_count == 0


class TestCLIFlagWiring:
    """The argparse subparsers must accept --auto-render on both hook commands."""

    def test_detect_artifact_candidate_accepts_flag(self):
        from core.cli import main

        # The flag is parsed by main(); --help would print and exit. We just
        # need to confirm the parser doesn't reject the flag during a dry run.
        with patch("core.cli._cmd_detect_artifact_candidate", return_value=0) as cmd:
            main(["detect-artifact-candidate", "--auto-render", "some/path.md"])
            assert cmd.called
            ns = cmd.call_args.args[0]
            assert ns.auto_render is True
            assert ns.tool_output == "some/path.md"

    def test_copilot_post_tool_use_accepts_flag(self):
        from core.cli import main

        with patch("core.cli._cmd_copilot_post_tool_use", return_value=0) as cmd:
            main(["copilot-post-tool-use", "--auto-render"])
            assert cmd.called
            ns = cmd.call_args.args[0]
            assert ns.auto_render is True
