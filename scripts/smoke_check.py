#!/usr/bin/env python3
"""End-to-end smoke check for a running ci-mergebase service.

Usage:
    python scripts/smoke_check.py [base_url]

Default base URL: http://127.0.0.1:8000
Exits non-zero if any assertion fails.  This is the script used to verify the
Docker Compose / local uvicorn deployment after ``docker compose up``.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000"
failures: list[str] = []


def get(path: str) -> tuple[int, dict | list | str]:
    req = urllib.request.Request(BASE + path, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8")
            ctype = resp.headers.get("Content-Type", "")
            return resp.status, json.loads(raw) if "json" in ctype else raw
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except json.JSONDecodeError:
            return exc.code, raw


def check(name: str, condition: bool, detail: str = "") -> None:
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" -- {detail}" if detail and not condition else ""))
    if not condition:
        failures.append(name)


def main() -> int:
    status, health = get("/healthz")
    check("healthz 200", status == 200, str(status))
    check("healthz repo ok", isinstance(health, dict) and health.get("repo_exists") is True,
          str(health))

    status, branches = get("/api/v1/branches")
    names = {b["name"] for b in branches} if isinstance(branches, list) else set()
    check("branches include main/feature/login",
          status == 200 and {"main", "feature/login"} <= names, str(names))
    check("branches include hotfix and criss-cross pair",
          {"release/hotfix-ttl", "criss/x", "criss/y"} <= names, str(names))

    status, schema = get("/openapi.json")
    params = {p["name"]: p for p in schema["paths"]["/api/v1/resolve"]["get"]["parameters"]}
    check("/openapi.json enum dropdowns",
          status == 200
          and "main" in params["target_branch"]["schema"].get("enum", [])
          and "feature/login" in params["source_branch"]["schema"].get("enum", []),
          str(params.get("target_branch", {}).get("schema")))

    status, docs = get("/docs")
    check("/docs serves Swagger UI", status == 200 and isinstance(docs, str) and "swagger" in docs.lower())

    # Budget 0 -> explicit unverified + full-suite advice, zero fetches.
    status, d0 = get("/api/v1/resolve?target_branch=main&source_branch=feature/login&budget=0")
    check("budget=0 HTTP 200", status == 200, str(status))
    check("budget=0 unverified", d0.get("status") == "unverified", d0.get("reason", ""))
    check("budget=0 advises full suite",
          d0.get("recommendation") == "run_full_test_suite", d0.get("recommendation"))
    check("budget=0 zero fetches/layers",
          d0["deepening"]["supplemental_fetch_count"] == 0
          and d0["deepening"]["target_layers"] == 0
          and d0["deepening"]["source_layers"] == 0)

    # Budget 6: candidate M6 is already reachable in the truncated graph, but
    # unrelated shallow cuts remain — the fixed verifier must refuse it instead
    # of certifying the first common ancestor (the old-ancestor misjudgment).
    status, d6 = get("/api/v1/resolve?target_branch=main&source_branch=feature/login&budget=6")
    check("budget=6 HTTP 200", status == 200, str(status))
    check("budget=6 refuses stale-cut candidate", d6.get("status") == "unverified",
          d6.get("reason", ""))
    blocking = d6.get("verification", {}).get("blocking_shallow_cuts", [])
    check("budget=6 names blocking shallow cuts", len(blocking) >= 1,
          json.dumps(blocking))
    check("budget=6 advises full suite",
          d6.get("recommendation") == "run_full_test_suite", d6.get("recommendation"))

    # Budget 15: every remaining cut is beneath M6 -> verified unique base.
    status, d15 = get("/api/v1/resolve?target_branch=main&source_branch=feature/login&budget=15")
    check("budget=15 HTTP 200", status == 200, str(status))
    check("budget=15 verified", d15.get("status") == "verified", d15.get("reason", ""))
    mb = d15.get("merge_base") or {}
    check("budget=15 base is M6 tracing middleware",
          mb.get("subject") == "main: add tracing middleware", str(mb))
    dp15 = d15.get("deepening", {})
    check("budget=15 accounting 8 target / 7 source / 12 fetches",
          dp15.get("target_layers") == 8 and dp15.get("source_layers") == 7
          and dp15.get("total_layers") == 15
          and dp15.get("supplemental_fetch_count") == 12,
          json.dumps({k: dp15.get(k) for k in ("target_layers", "source_layers",
                                               "total_layers", "supplemental_fetch_count")}))
    check("budget=15 cross-check matched",
          d15.get("verification", {}).get("python_crosscheck_match") is True)
    check("budget=15 no blocking cuts remain",
          d15.get("verification", {}).get("blocking_shallow_cuts") == [])
    files = {f["path"]: f["status"] for f in d15.get("changed_files", [])}
    expected = {
        "app/routers/__init__.py": "added",
        "app/routers/login.py": "added",
        "app/security.py": "added",
        "app/settings.py": "modified",
        "tests/test_login.py": "added",
    }
    check("budget=15 changed files exactly the login set", files == expected,
          json.dumps(files, ensure_ascii=False))
    check("budget=15 diff stat",
          d15.get("diff_stat", {}).get("files") == 5
          and d15["diff_stat"]["insertions"] > 0
          and d15["diff_stat"]["deletions"] >= 1,
          str(d15.get("diff_stat")))
    check("budget=15 selective recommendation",
          d15.get("recommendation") == "selective_test_selection")

    # Hotfix scenario: base A1 certified while it is still the shallow cut,
    # i.e. history is not fully fetched yet the unique base is provable.
    status, dh = get("/api/v1/resolve?target_branch=main&source_branch=release/hotfix-ttl&budget=11")
    check("hotfix HTTP 200", status == 200, str(status))
    check("hotfix verified with incomplete history", dh.get("status") == "verified",
          dh.get("reason", ""))
    check("hotfix base is A1 settings module",
          (dh.get("merge_base") or {}).get("subject") == "main: add settings module",
          str(dh.get("merge_base")))
    check("hotfix candidate itself sits on the shallow cut",
          dh.get("verification", {}).get("candidate_is_shallow_boundary") is True)
    check("hotfix no blocking cuts",
          dh.get("verification", {}).get("blocking_shallow_cuts") == [])
    check("hotfix diff only contains its own file",
          {f["path"] for f in dh.get("changed_files", [])} == {"hotfix_ttl.py"})

    # Criss-cross: two real merge bases must never collapse into one answer.
    status, dc = get("/api/v1/resolve?target_branch=criss/x&source_branch=criss/y&budget=40")
    check("criss-cross stays unverified",
          status == 200 and dc.get("status") == "unverified"
          and dc.get("recommendation") == "run_full_test_suite", str(status))
    check("criss-cross reports both merge bases",
          len(dc.get("verification", {}).get("merge_bases_all", [])) == 2,
          json.dumps(dc.get("verification", {}), ensure_ascii=False))

    # POST parity and error mapping.
    req = urllib.request.Request(
        BASE + "/api/v1/resolve",
        data=json.dumps({"target_branch": "main", "source_branch": "feature/login",
                         "budget": 15}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            post_d = json.loads(resp.read().decode())
            post_status = resp.status
    except urllib.error.HTTPError as exc:
        post_status, post_d = exc.code, json.loads(exc.read().decode())
    check("POST /resolve verified", post_status == 200 and post_d.get("status") == "verified",
          str(post_d)[:300])

    status, err = get("/api/v1/resolve?target_branch=main&source_branch=ghost&budget=6")
    check("unknown branch -> 404", status == 404 and err.get("detail", {}).get("error") == "unknown_branch",
          str(status))

    status, _ = get("/api/v1/resolve?budget=-1")
    check("negative budget -> 422", status == 422, str(status))

    print("\n" + ("ALL SMOKE CHECKS PASSED" if not failures else f"{len(failures)} FAILURES: {failures}"))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
