"""Core resolver tests: genuine shallow start, the stale-cut hazard, the
"base certified while its own parents are missing" relaxation, budget
exhaustion, criss-cross refusal and the no-false-positive sweep."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.gitops import MergeBaseResolver, UnknownBranchError

# Under the corrected verifier the login pair becomes provable only once every
# shallow cut on both end-to-tip paths sits beneath M6: 8 target layers and
# 7 source layers (12 real supplemental fetches; round-robin spends 15 slots).
VERIFIED_BUDGET = 15
# The linear hotfix pair proves at A1 while A1 itself is still the shallow cut.
HOTFIX_VERIFIED_BUDGET = 11


def _git(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=str(cwd), text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=check)


def test_fresh_clone_is_a_real_depth1_shallow_clone(resolver: MergeBaseResolver,
                                                    sample_info: dict, tmp_path: Path) -> None:
    clone_dir = tmp_path / "shallow-clone"
    info = resolver._create_shallow_clone(clone_dir)

    shallow_file = clone_dir / ".git" / "shallow"
    assert shallow_file.exists()
    boundaries = set(shallow_file.read_text().split())
    # Both pinned tips are depth-1 boundaries.
    assert sample_info["target_sha"] in boundaries
    assert sample_info["source_sha"] in boundaries
    assert info["shallow_boundary_count"] >= 2
    # The true merge base M6 is NOT present after a depth-1 clone.
    assert not resolver._commit_present(sample_info["expected_merge_base_sha"], clone_dir)


def test_naive_depth1_merge_base_misses_true_base(resolver: MergeBaseResolver,
                                                  sample_info: dict, tmp_path: Path) -> None:
    """The headline hazard: plain `git merge-base` on the depth-1 clone either
    fails or cannot return the true unique base.  The service must not trust
    that state."""
    clone_dir = tmp_path / "naive-clone"
    resolver._create_shallow_clone(clone_dir)

    proc = _git(["merge-base", "--all",
                 sample_info["target_sha"], sample_info["source_sha"]],
                clone_dir, check=False)
    naive = [line.strip() for line in proc.stdout.splitlines() if line.strip()]

    true_base = sample_info["expected_merge_base_sha"]
    # Depth 1 has no common ancestor at all in this topology.
    assert naive == [] or all(sha != true_base for sha in naive)


def test_verifier_refuses_unique_candidate_while_unrelated_cut_remains(
        resolver: MergeBaseResolver, sample_info: dict, tmp_path: Path) -> None:
    """White-box guard for the fixed bug: even if git prints a unique
    candidate M, an unrelated shallow cut reachable from the source tip can
    still hide a nearer/parallel base, so the verifier must refuse."""
    clone_dir = tmp_path / "cut-clone"
    resolver._create_shallow_clone(clone_dir)
    m6 = sample_info["expected_merge_base_sha"]
    l1 = sample_info["anchors"]["L1"]

    # Unshallow everything, then graft L1 (reachable from the source tip, not
    # an ancestor of M6) as the only cut: the exact false-positive shape the
    # old verifier certified.
    _git(["fetch", "--quiet", "--unshallow"], clone_dir)
    (clone_dir / ".git" / "shallow").write_text(l1 + "\n")

    candidates = resolver._git_merge_bases(clone_dir,
                                           sample_info["target_sha"],
                                           sample_info["source_sha"])
    assert candidates == [m6]  # git itself happily reports the unique M6
    verdict = resolver._verify(clone_dir, sample_info["target_sha"],
                               sample_info["source_sha"], candidates)
    assert verdict["verified"] is False
    assert l1 in verdict["blocking_shallow_cuts"]
    assert any("截断点" in b for b in verdict["blockers"])


def test_verifier_accepts_unique_candidate_that_is_itself_the_cut(
        resolver: MergeBaseResolver, sample_info: dict, tmp_path: Path) -> None:
    """The required relaxation: when every remaining cut is the candidate M
    itself (its parent objects are still missing), M must already be
    certified — nothing older than M can change the merge base."""
    clone_dir = tmp_path / "base-on-cut-clone"
    resolver._create_shallow_clone(clone_dir)
    a1 = sample_info["expected_hotfix_merge_base_sha"]

    # Full objects, but graft exactly A1: A1 is the unique base of main and
    # the hotfix tip, and it is the only remaining cut.
    _git(["fetch", "--quiet", "--unshallow"], clone_dir)
    (clone_dir / ".git" / "shallow").write_text(a1 + "\n")

    candidates = resolver._git_merge_bases(
        clone_dir, sample_info["target_sha"], sample_info["hotfix_sha"])
    assert candidates == [a1]
    verdict = resolver._verify(clone_dir, sample_info["target_sha"],
                               sample_info["hotfix_sha"], candidates)
    assert verdict["verified"] is True
    assert verdict["candidate_is_shallow_boundary"] is True
    assert verdict["blocking_shallow_cuts"] == []


def test_root_commit_is_never_a_blocking_cut(resolver: MergeBaseResolver,
                                             sample_info: dict, tmp_path: Path) -> None:
    """A marker on a parentless root hides nothing: reconcile must drop it."""
    clone_dir = tmp_path / "root-cut-clone"
    resolver._create_shallow_clone(clone_dir)
    root = sample_info["anchors"]["R"]
    shallow = clone_dir / ".git" / "shallow"
    shallow.write_text(shallow.read_text() + root + "\n")

    kept = resolver.reconcile_shallow(clone_dir)
    assert root not in kept


def test_budget_zero_only_uses_depth1_and_recommends_full_tests(
        resolver: MergeBaseResolver, sample_info: dict) -> None:
    out = resolver.resolve("main", "feature/login", 0)
    assert out.status == "unverified"
    assert out.merge_base_sha is None
    assert out.fetch_log == []
    assert out.supplemental_fetch_count == 0
    assert out.target_layers == 0 and out.source_layers == 0
    assert out.recommendation == "run_full_test_suite"
    assert "额度为 0" in (out.reason or "")
    assert out.to_response()["deepening"]["supplemental_fetch_count"] == 0


def test_budget_below_threshold_exhausts_quota_without_verifying(
        resolver: MergeBaseResolver, sample_info: dict) -> None:
    out = resolver.resolve("main", "feature/login", VERIFIED_BUDGET - 1)
    assert out.status == "unverified"
    assert out.merge_base_sha is None
    assert out.total_layers == VERIFIED_BUDGET - 1
    assert all(rec.ok for rec in out.fetch_log)
    assert out.recommendation == "run_full_test_suite"
    assert f"{VERIFIED_BUDGET - 1} 层额度已用尽" in (out.reason or "")
    assert out.blockers  # concrete reason recorded
    # The stale-cut hazard must be visible in the response once M6 is reachable.
    assert "全量测试" in (out.reason or "")


def test_budget_threshold_verifies_unique_base_and_returns_login_diff(
        resolver: MergeBaseResolver, sample_info: dict) -> None:
    out = resolver.resolve("main", "feature/login", VERIFIED_BUDGET)
    assert out.status == "verified", out.reason
    assert out.merge_base_sha == sample_info["expected_merge_base_sha"]
    assert out.merge_base_subject == "main: add tracing middleware"
    assert out.all_merge_bases == [sample_info["expected_merge_base_sha"]]
    assert out.candidate_is_shallow_boundary is False
    assert out.blocking_shallow_cuts == []
    assert out.python_crosscheck_match is True

    # Accounting is reported honestly per end, including no-op layers whose
    # generation had already arrived via the other side.
    assert out.target_layers == 8
    assert out.source_layers == 7
    assert out.total_layers == VERIFIED_BUDGET
    assert out.supplemental_fetch_count == 12
    assert [rec.side for rec in out.fetch_log] == (
        ["target", "source"] * 7 + ["target"])
    # Every fetch record says which end/layer it belongs to and what it added.
    for rec in out.fetch_log:
        assert rec.ok
        assert rec.layer >= 1
        if rec.fetch_invoked:
            assert rec.added_commit_count >= 1
            assert rec.missing_shas
        else:
            assert rec.missing_shas == [] and rec.added_commit_count == 0

    paths = {f["path"]: f["status"] for f in out.changed_files}
    assert paths == {
        "app/routers/__init__.py": "added",
        "app/routers/login.py": "added",
        "app/security.py": "added",
        "app/settings.py": "modified",
        "tests/test_login.py": "added",
    }
    assert out.diff_stat is not None
    assert out.diff_stat["files"] == 5
    assert out.diff_stat["insertions"] > 0 and out.diff_stat["deletions"] >= 1
    assert out.recommendation == "selective_test_selection"

    # The serialized response must be fully JSON-ready.
    import json
    json.dumps(out.to_response(), ensure_ascii=False)


def test_budget_is_a_cap_not_a_target(resolver: MergeBaseResolver) -> None:
    """Larger budgets stop as soon as the base is verifiable."""
    out = resolver.resolve("main", "feature/login", 40)
    assert out.status == "verified"
    assert out.total_layers == VERIFIED_BUDGET
    assert out.supplemental_fetch_count == 12


@pytest.mark.parametrize("budget", list(range(0, 17)))
def test_budget_sweep_never_returns_a_wrong_base(
        resolver: MergeBaseResolver, sample_info: dict, budget: int) -> None:
    """Property test against the known full-history truth: every budget below
    the threshold must yield an explicit unverified result (never a guessed
    base); every budget at/above it must return exactly the true M6."""
    out = resolver.resolve("main", "feature/login", budget)
    true_base = sample_info["expected_merge_base_sha"]
    if budget < VERIFIED_BUDGET:
        assert out.status == "unverified"
        assert out.merge_base_sha is None
        assert out.recommendation == "run_full_test_suite"
    else:
        assert out.status == "verified"
        assert out.merge_base_sha == true_base


def test_hotfix_verifies_while_base_parents_are_still_missing(
        resolver: MergeBaseResolver, sample_info: dict) -> None:
    """The second headline requirement: on the long linear hotfix branch the
    unique base A1 is certified even though A1 is itself still the shallow
    cut (its parent R has not been fetched).  Fetching stops immediately."""
    out = resolver.resolve("main", "release/hotfix-ttl", HOTFIX_VERIFIED_BUDGET)
    assert out.status == "verified", out.reason
    assert out.merge_base_sha == sample_info["expected_hotfix_merge_base_sha"]
    assert out.candidate_is_shallow_boundary is True
    assert out.blocking_shallow_cuts == []
    # Stopped on the spot: no layer beyond the threshold was spent.
    assert out.total_layers == HOTFIX_VERIFIED_BUDGET
    # A1..hotfix-tip change set is just the branch's own tracking file.
    paths = {f["path"]: f["status"] for f in out.changed_files}
    assert paths == {"hotfix_ttl.py": "added"}

    # One budget earlier must still refuse, rather than guessing.
    early = resolver.resolve("main", "release/hotfix-ttl",
                             HOTFIX_VERIFIED_BUDGET - 1)
    assert early.status == "unverified"
    assert early.merge_base_sha is None
    assert early.recommendation == "run_full_test_suite"


def test_criss_cross_never_certifies_a_single_base(resolver: MergeBaseResolver,
                                                   sample_info: dict) -> None:
    """Parallel merge bases: even with a generous budget the answer must stay
    unverified and recommend the full suite, never reporting one of the two
    bases as if it were unique."""
    out = resolver.resolve("criss/x", "criss/y", 40)
    assert out.status == "unverified"
    assert out.merge_base_sha is None
    assert out.recommendation == "run_full_test_suite"
    assert any("合并基点" in b for b in out.blockers)
    # Both sides reach their roots quickly; extra budget cannot manufacture
    # uniqueness and fetching stops making progress.
    assert out.supplemental_fetch_count <= 6


def test_unknown_branch_raises(resolver: MergeBaseResolver) -> None:
    with pytest.raises(UnknownBranchError):
        resolver.resolve("main", "does-not-exist", 5)


def test_same_endpoint_is_trivially_verified(resolver: MergeBaseResolver,
                                              sample_info: dict) -> None:
    out = resolver.resolve("main", "main", 0)
    assert out.status == "verified"
    assert out.merge_base_sha == sample_info["target_sha"]
    assert out.changed_files == []
    assert out.diff_stat == {"files": 0, "insertions": 0, "deletions": 0}
