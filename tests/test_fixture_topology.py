"""Tests for the bundled merge-commit sample topology."""

from __future__ import annotations

import subprocess
from pathlib import Path

from app.fixture import MERGE_BASE_SUBJECT


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=str(cwd), text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)


def test_sample_contains_four_merge_commits(sample_info: dict) -> None:
    repo = Path(sample_info["path"])
    merges = _git(["rev-list", "--merges", "--oneline", "--all"], repo).stdout.strip().splitlines()
    subjects = " | ".join(merges)
    # Two scenario merges (payments, login) plus the criss-cross pair.
    assert len(merges) == 4, f"expected exactly 4 merge commits, got: {subjects}"
    assert any("Merge branch 'feature/payments' into main" in line for line in merges)
    assert any("Merge branch 'main' into feature/login" in line for line in merges)
    assert any("Merge branch 'criss/y' into criss/x" in line for line in merges)
    assert any("Merge criss/x tip (pinned X1) into criss/y" in line for line in merges)


def test_true_unique_merge_base_is_m6(sample_info: dict) -> None:
    repo = Path(sample_info["path"])
    mb = _git(["merge-base", sample_info["target_sha"], sample_info["source_sha"]], repo).stdout.strip()
    assert mb == sample_info["expected_merge_base_sha"]
    assert mb == sample_info["actual_merge_base_sha"]
    subject = _git(["log", "-1", "--format=%s", mb], repo).stdout.strip()
    assert subject == MERGE_BASE_SUBJECT


def test_full_repo_diff_base_to_source_is_login_files(sample_info: dict) -> None:
    repo = Path(sample_info["path"])
    mb = sample_info["expected_merge_base_sha"]
    out = _git(["diff", "--name-status", mb, sample_info["source_sha"]], repo).stdout
    entries = [line.split("\t") for line in out.strip().splitlines()]
    paths = {parts[-1] for parts in entries}
    assert paths == {
        "app/routers/__init__.py",
        "app/routers/login.py",
        "app/security.py",
        "app/settings.py",
        "tests/test_login.py",
    }
    statuses = {parts[-1]: parts[0] for parts in entries}
    assert statuses["app/settings.py"] == "M"
    assert statuses["app/routers/login.py"] == "A"
    assert statuses["tests/test_login.py"] == "A"


def test_hotfix_branch_merge_base_is_a1(sample_info: dict) -> None:
    """The long linear hotfix branch forked at A1 keeps A1 as its unique base."""
    repo = Path(sample_info["path"])
    mb = _git(["merge-base", sample_info["target_sha"], sample_info["hotfix_sha"]],
              repo).stdout.strip()
    assert mb == sample_info["expected_hotfix_merge_base_sha"]
    subject = _git(["log", "-1", "--format=%s", mb], repo).stdout.strip()
    assert subject == "main: add settings module"
    # A1 itself has a parent (R) in the full graph — so "parents not yet
    # fetched" is a real state, not a vacuous boundary case.
    parents = _git(["cat-file", "commit", mb], repo).stdout.splitlines()
    assert any(line.startswith("parent ") for line in parents)


def test_criss_cross_pair_has_two_real_merge_bases(sample_info: dict) -> None:
    """The criss-cross fixture genuinely has two maximal common ancestors."""
    repo = Path(sample_info["path"])
    proc = subprocess.run(
        ["git", "merge-base", "--all",
         sample_info["criss_x_sha"], sample_info["criss_y_sha"]],
        cwd=str(repo), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)
    bases = sorted(line.strip() for line in proc.stdout.splitlines() if line.strip())
    assert len(bases) == 2
    assert bases == sorted([
        sample_info["anchors"]["X1"], sample_info["anchors"]["Y1"],
    ])


def test_branches_present(sample_info: dict) -> None:
    repo = Path(sample_info["path"])
    names = _git(["for-each-ref", "--format=%(refname:short)", "refs/heads"], repo).stdout.split()
    assert set(names) == {
        "main", "feature/login", "feature/payments",
        "release/hotfix-ttl", "criss/x", "criss/y",
    }
