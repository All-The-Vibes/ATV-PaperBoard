"""Tests for ``paperboard uninstall``.

Covers the safety guard (refuses to delete unrecognized dirs), the dry-run
default, ``--yes`` execution, ``--keep-artifacts`` partial cleanup, and
``--all-harnesses`` enumeration. The full execute paths are validated against
ephemeral tmp_path directories so we never touch the developer's real
artifact dir.
"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# ── helpers ──────────────────────────────────────────────────────────────────

def _seed_artifact_dir(art: Path, *, with_sentinel: bool = True) -> None:
    """Plant a realistic triple set + gallery + suggestion-cooldown sentinel."""
    art.mkdir(parents=True, exist_ok=True)
    (art / "report.html").write_text("<html/>", encoding="utf-8")
    (art / "report.DESIGN.md").write_text("d", encoding="utf-8")
    (art / "report.meta.yaml").write_text("m", encoding="utf-8")
    (art / "status.html").write_text("<html/>", encoding="utf-8")
    (art / "status.DESIGN.md").write_text("d", encoding="utf-8")
    (art / "status.meta.yaml").write_text("m", encoding="utf-8")
    (art / "gallery.html").write_text("<html/>", encoding="utf-8")
    (art / "gallery.DESIGN.md").write_text("gd", encoding="utf-8")
    (art / "gallery.meta.yaml").write_text("gm", encoding="utf-8")
    if with_sentinel:
        (art / ".suggest-cooldown").write_text("0", encoding="utf-8")


def _run_uninstall(*, yes: bool, all_harnesses: bool = False, keep_artifacts: bool = False) -> str:
    """Invoke ``_cmd_uninstall`` and return stdout."""
    from core.cli import _cmd_uninstall, _detect_harness

    captured = io.StringIO()
    with patch.object(sys, "stdout", captured):
        rc = _cmd_uninstall(
            argparse.Namespace(
                yes=yes,
                all_harnesses=all_harnesses,
                keep_artifacts=keep_artifacts,
            ),
            _detect_harness(),
        )
    assert rc == 0
    return captured.getvalue()


# ── safety guard ─────────────────────────────────────────────────────────────

class TestSafetyGuard:
    """``--yes`` must refuse to delete a dir that doesn't look like ours.

    Regression: an earlier draft of ``_looks_like_paperboard_dir`` matched
    "atv-paperboard" anywhere in path.parts, which falsely accepted the repo
    checkout itself as "ours".
    """

    def test_user_dir_with_repo_segment_in_path_is_refused(
        self, tmp_path, monkeypatch
    ):
        """Even if a parent dir is named ``atv-paperboard``, the artifact
        dir basename is what matters. ``not-ours`` is not in our basename
        allowlist and has no sentinel → must skip."""
        repo_like = tmp_path / "atv-paperboard" / "_release-proof" / "not-ours"
        repo_like.mkdir(parents=True)
        sacred = repo_like / "my-thesis.html"
        sacred.write_text("DO NOT DELETE", encoding="utf-8")

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(repo_like))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=True)
        assert "SKIPPED" in out
        assert sacred.exists(), "uninstall must not delete files in unrecognized dirs"
        assert sacred.read_text(encoding="utf-8") == "DO NOT DELETE"

    def test_recognized_basename_accepted(self, tmp_path, monkeypatch):
        """A dir whose basename matches our allowlist passes the guard."""
        art = tmp_path / "paperboard-artifacts"
        _seed_artifact_dir(art, with_sentinel=False)

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(art))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=True)
        assert "SKIPPED" not in out
        assert not (art / "report.html").exists()

    def test_sentinel_presence_overrides_unknown_basename(
        self, tmp_path, monkeypatch
    ):
        """A dir with a non-allowlisted basename but a sentinel file is
        still trusted (it was an artifact dir from a prior run)."""
        art = tmp_path / "custom-output-dir"
        _seed_artifact_dir(art, with_sentinel=True)

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(art))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=True)
        assert "SKIPPED" not in out
        assert not (art / ".suggest-cooldown").exists()


# ── dry run default ──────────────────────────────────────────────────────────

class TestDryRunDefault:
    """No --yes flag means dry run: print plan, change nothing."""

    def test_dry_run_lists_files_without_deleting(self, tmp_path, monkeypatch):
        art = tmp_path / "paperboard-artifacts"
        _seed_artifact_dir(art)
        seeded = list(art.iterdir())

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(art))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=False)
        assert "DRY RUN" in out
        assert "Would remove 10 file(s)" in out
        # File system unchanged.
        assert sorted(art.iterdir()) == sorted(seeded)


# ── --yes execute ────────────────────────────────────────────────────────────

class TestYesExecute:
    """--yes actually removes files."""

    def test_full_execute_removes_everything_and_rmdirs(
        self, tmp_path, monkeypatch
    ):
        art = tmp_path / "paperboard-artifacts"
        _seed_artifact_dir(art)

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(art))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=True)
        assert "Removed 10 file(s)" in out
        # Dir was empty after sweep → should also be removed.
        assert not art.exists()

    def test_idempotent_rerun_is_noop(self, tmp_path, monkeypatch):
        art = tmp_path / "paperboard-artifacts"
        # Don't seed anything; dir doesn't even exist.
        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(art))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=True)
        assert "Removed 0 file(s)" in out


# ── --keep-artifacts ─────────────────────────────────────────────────────────

class TestKeepArtifacts:
    """--keep-artifacts preserves triples; only sentinels + gallery + cache go."""

    def test_keep_artifacts_only_removes_sentinels_and_gallery(
        self, tmp_path, monkeypatch
    ):
        art = tmp_path / "paperboard-artifacts"
        _seed_artifact_dir(art)

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(art))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=True, keep_artifacts=True)
        # 1 sentinel + 3 gallery files = 4.
        assert "Removed 4 file(s)" in out
        # Triples must still be there.
        assert (art / "report.html").exists()
        assert (art / "report.DESIGN.md").exists()
        assert (art / "report.meta.yaml").exists()
        assert (art / "status.html").exists()
        # Sentinel + gallery gone.
        assert not (art / ".suggest-cooldown").exists()
        assert not (art / "gallery.html").exists()
        assert not (art / "gallery.DESIGN.md").exists()
        assert not (art / "gallery.meta.yaml").exists()


# ── --all-harnesses ──────────────────────────────────────────────────────────

class TestAllHarnesses:
    """--all-harnesses enumerates every known harness's default artifact dir."""

    def test_all_harnesses_lists_each_known_harness(
        self, tmp_path, monkeypatch
    ):
        """Set env so each harness resolves to a unique sub-path. The dry
        run output must mention every harness label."""
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.setenv("COPILOT_HOME", str(fake_home / ".copilot"))
        monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(fake_home / ".claude" / "artifacts"))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "standalone")
        monkeypatch.delenv("PAPERBOARD_ARTIFACT_DIR", raising=False)

        out = _run_uninstall(yes=False, all_harnesses=True)
        for label in ("[claude-code]", "[codex]", "[copilot-cli]", "[standalone]"):
            assert label in out, f"--all-harnesses output missing {label}"


# ── unrecognized files left alone ────────────────────────────────────────────

class TestUnrecognizedFilesPreserved:
    """Even inside a known artifact dir, files we don't recognize stay."""

    def test_random_file_in_artifact_dir_is_not_deleted(
        self, tmp_path, monkeypatch
    ):
        art = tmp_path / "paperboard-artifacts"
        _seed_artifact_dir(art)
        # User dropped a random text file into the artifact dir.
        unrecognized = art / "user-notes.txt"
        unrecognized.write_text("KEEP ME", encoding="utf-8")

        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(art))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")

        out = _run_uninstall(yes=True)
        assert "keep (unrecognized)" in out
        assert unrecognized.exists()
        assert unrecognized.read_text(encoding="utf-8") == "KEEP ME"


# ── upgrade cache ────────────────────────────────────────────────────────────

class TestUpgradeCache:
    """The ~/.atv-paperboard/upgrade-cache.json file is always swept."""

    def test_upgrade_cache_removed_on_yes(self, tmp_path, monkeypatch):
        fake_home = tmp_path / "home"
        cache_dir = fake_home / ".atv-paperboard"
        cache_dir.mkdir(parents=True)
        cache_file = cache_dir / "upgrade-cache.json"
        cache_file.write_text('{"latest":"0.1.2"}', encoding="utf-8")

        # Path.home() reads USERPROFILE on Windows, HOME on POSIX.
        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")
        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "art"))

        _run_uninstall(yes=True)
        assert not cache_file.exists()
        assert not cache_dir.exists()  # Empty after sweep → rmdir'd

    def test_upgrade_cache_dry_run_preserves(self, tmp_path, monkeypatch):
        fake_home = tmp_path / "home"
        cache_dir = fake_home / ".atv-paperboard"
        cache_dir.mkdir(parents=True)
        cache_file = cache_dir / "upgrade-cache.json"
        cache_file.write_text('{"latest":"0.1.2"}', encoding="utf-8")

        monkeypatch.setenv("HOME", str(fake_home))
        monkeypatch.setenv("USERPROFILE", str(fake_home))
        monkeypatch.setenv("PAPERBOARD_HARNESS", "copilot-cli")
        monkeypatch.setenv("PAPERBOARD_ARTIFACT_DIR", str(tmp_path / "art"))

        _run_uninstall(yes=False)
        assert cache_file.exists()


# ── CLI flag wiring ──────────────────────────────────────────────────────────

class TestUninstallCLIWiring:
    """argparse subcommand accepts our flags."""

    def test_uninstall_subcommand_registered(self):
        from core.cli import main

        with pytest.raises(SystemExit) as exc:
            main(["uninstall", "--help"])
        assert exc.value.code == 0
