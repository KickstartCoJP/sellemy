"""Release one approved article via protected GitHub PR, not direct main push."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import re
import subprocess
import time
from pathlib import Path

REPO = "KickstartCoJP/sellemy"
GH = "/opt/homebrew/bin/gh"


class ArticleReleaseError(RuntimeError):
    pass


def _run(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(args, cwd=root, capture_output=True, text=True, timeout=45)
    except subprocess.TimeoutExpired as exc:
        raise ArticleReleaseError("publication command timed out; reconcile exact pinned version") from exc
    if check and result.returncode:
        raise ArticleReleaseError((result.stderr or result.stdout).strip())
    return result


def _gh(root: Path, *args: str) -> dict:
    result = _run(root, GH, *args)
    return json.loads(result.stdout)


def _version_paths(slug: str) -> tuple[str, ...]:
    return tuple(f"data/{part}/{slug}.json" for part in
                 ("payloads", "evidence", "acceptance", "eyecatch-receipts")) + (f"img/{slug}/{slug}.webp",)


def _blobs(root: Path, commit: str, paths: tuple[str, ...]) -> dict[str, str]:
    result = {path: _run(root, "git", "rev-parse", f"{commit}:{path}").stdout.strip()
              for path in paths}
    if not all(re.fullmatch(r"[0-9a-f]{40}", value) for value in result.values()):
        raise ArticleReleaseError("release artifact identity missing")
    return result


def _write_pin(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".release-pin-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


_PR_FIELDS = "number,headRefName,headRefOid,state,mergeCommit,baseRefName,isCrossRepository"


def _check_pr(pr: dict, pinned: dict, base: str, branch: str) -> str:
    if (pr.get("baseRefName") != "main" or pr.get("isCrossRepository") is not False
            or pr.get("headRefName") != branch):
        raise ArticleReleaseError("publication PR target changed")
    head = pr.get("headRefOid")
    if pinned.get(head) != base:
        raise ArticleReleaseError("publication PR head was not pinned for this base")
    return head


def _versioned_pr(root: Path, slug: str, candidate: str, base: str, *,
                  review_id: str, state_dir: Path, actor: str) -> tuple[str, dict]:
    """Reuse the exact candidate on the same base; retire only our stale PR.

    The caller holds PublishGate. A fresh base needs a fresh publication unit
    and a new branch to satisfy the existing pre-push gate, never a force push.
    No replacement is opened until every known old PR is conclusively retired.
    """
    paths = _version_paths(slug)
    blobs = _blobs(root, candidate, paths)
    identity = {"review_id": review_id, "slug": slug, "actor": actor, "blobs": blobs}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    file = state_dir / f"{key}.json"
    if file.exists():
        try:
            pin = json.loads(file.read_text())
        except (OSError, ValueError) as exc:
            raise ArticleReleaseError("publication pin unreadable; refusing a replacement") from exc
        if (pin.get("identity") != identity or not isinstance(pin.get("candidates"), dict)
                or not isinstance(pin.get("bases"), dict)):
            raise ArticleReleaseError("publication pin identity changed")
    else:
        pin = {"identity": identity, "candidates": {}, "bases": {}}
    def branch_for(revision):
        return f"article-release/{slug}-v{key[:24]}-b{revision[:16]}"
    pin["candidates"][candidate] = base
    pin["bases"].setdefault(base, {"branch": branch_for(base)})
    _write_pin(file, pin)

    # Observe the complete history of this pinned version before changing any
    # branch. A previously merged PR takes precedence over another attempt.
    observed = {}
    merged = []
    for revision, entry in pin["bases"].items():
        branch = entry.get("branch")
        if not re.fullmatch(r"[0-9a-f]{40}", revision) or branch != branch_for(revision):
            raise ArticleReleaseError("publication base pin invalid")
        if revision != base and _run(root, "git", "merge-base", "--is-ancestor",
                                      revision, base, check=False).returncode:
            raise ArticleReleaseError("publication main history changed unexpectedly")
        prs = _gh(root, "pr", "list", "--repo", REPO, "--head", branch, "--state", "all",
                  "--limit", "10", "--json", _PR_FIELDS)
        if not isinstance(prs, list) or len(prs) > 1:
            raise ArticleReleaseError("publication version has ambiguous PR history")
        pr = prs[0] if prs else None
        known = entry.get("pr_number")
        if pr is None and known is None and entry.get("create_requested") and revision != base:
            # A create response could have been lost just before main advanced.
            # Verify the exact old branch via the REST listing as well before
            # creating any replacement; never infer absence from a transport error.
            owner = REPO.split("/", 1)[0]
            rest = _gh(root, "api", "-X", "GET", f"repos/{REPO}/pulls",
                       "-f", "state=all", "-f", f"head={owner}:{branch}", "-f", "per_page=10")
            if not isinstance(rest, list) or len(rest) > 1:
                raise ArticleReleaseError("publication old PR lookup ambiguous")
            if rest:
                pr = _gh(root, "pr", "view", str(rest[0]["number"]), "--repo", REPO, "--json", _PR_FIELDS)
        if known is not None:
            if not pr:
                pr = _gh(root, "pr", "view", str(known), "--repo", REPO, "--json", _PR_FIELDS)
            if pr.get("number") != known:
                raise ArticleReleaseError("publication PR number changed")
        if pr:
            head = _check_pr(pr, pin["candidates"], revision, branch)
            entry["pr_number"] = int(pr["number"])
            _write_pin(file, pin)
            if pr.get("state") == "MERGED":
                merged.append((head, pr))
                continue
            if pr.get("state") == "CLOSED":
                expected = {"number": pr["number"], "head": head}
                if (revision == base or entry.get("close_intent") != expected
                        or pr.get("mergeCommit")):
                    raise ArticleReleaseError("publication version PR was closed; not reopened")
                continue
            if pr.get("state") != "OPEN":
                raise ArticleReleaseError("publication PR state unknown")
        ref = f"refs/heads/{branch}"
        rows = _run(root, "git", "ls-remote", "--heads", "origin", ref).stdout.splitlines()
        if len(rows) > 1:
            raise ArticleReleaseError("publication branch identity ambiguous")
        remote = rows[0].split()[0] if rows else None
        if remote:
            if pin["candidates"].get(remote) != revision or (pr and remote != head):
                raise ArticleReleaseError("publication branch head was not pinned")
            _run(root, "git", "fetch", "origin", ref, "--quiet")
            if (_run(root, "git", "rev-parse", remote + "^").stdout.strip() != revision
                    or _blobs(root, remote, paths) != blobs):
                raise ArticleReleaseError("pinned publication artifact changed")
        elif pr:
            raise ArticleReleaseError("open publication PR lost its branch")
        observed[revision] = (pr, remote)
    if len(merged) > 1:
        raise ArticleReleaseError("multiple merged releases for the same version")
    if merged:
        if any(pr for pr, _ in observed.values()):
            raise ArticleReleaseError("merged version has an unexpected open PR")
        return merged[0]
    if sum(bool(pr) for pr, _ in observed.values()) > 1:
        raise ArticleReleaseError("multiple active PRs for the same version")

    # Real main advance: close only the exact obsolete, locally pinned PR.
    # Persist close intent first, so a lost response can be reconciled later.
    # Never force-push shared DB/catalog changes across the existing gate.
    for revision, (pr, remote) in observed.items():
        if revision == base or not pr:
            continue
        number = int(pr["number"])
        fresh = _gh(root, "pr", "view", str(number), "--repo", REPO, "--json", _PR_FIELDS)
        if _check_pr(fresh, pin["candidates"], revision, branch_for(revision)) != remote:
            raise ArticleReleaseError("obsolete publication PR changed")
        if fresh.get("state") == "MERGED":
            return remote, fresh
        if fresh.get("state") != "OPEN":
            raise ArticleReleaseError("obsolete publication PR no longer open")
        pin["bases"][revision]["close_intent"] = {"number": number, "head": remote}
        _write_pin(file, pin)
        _run(root, GH, "pr", "close", str(number), "--repo", REPO)
        closed = _gh(root, "pr", "view", str(number), "--repo", REPO, "--json", _PR_FIELDS)
        if _check_pr(closed, pin["candidates"], revision, branch_for(revision)) != remote:
            raise ArticleReleaseError("obsolete publication PR changed during retirement")
        if closed.get("state") == "MERGED":
            return remote, closed
        if closed.get("state") != "CLOSED" or closed.get("mergeCommit"):
            raise ArticleReleaseError("obsolete publication PR retirement not confirmed")

    branch = branch_for(base)
    pr, remote = observed[base]
    if remote:
        candidate = remote  # Same base: reuse exact original HTML and candidate.
    else:
        _run(root, "git", "push", "origin", f"{candidate}:refs/heads/{branch}")
    if not pr:
        # If creation response is lost, the exact branch remains the only
        # permitted retry target and GitHub admits at most one open PR for it.
        pin["bases"][base]["create_requested"] = True
        _write_pin(file, pin)
        _run(root, GH, "pr", "create", "--repo", REPO, "--base", "main",
             "--head", branch, "--title", f"{actor}承認済み記事の公開：{slug}",
             "--body", f"{actor}による当該版の公開承認・品質検査を通過した記事のみを公開。対象：{slug}。")
    pr = _gh(root, "pr", "view", branch, "--repo", REPO, "--json", _PR_FIELDS)
    if _check_pr(pr, pin["candidates"], base, branch) != candidate or pr.get("state") not in {"OPEN", "MERGED"}:
        raise ArticleReleaseError("publication PR changed during preparation")
    pin["bases"][base]["pr_number"] = int(pr["number"])
    _write_pin(file, pin)
    return candidate, pr


def _already_merged(root: Path, slug: str, candidate: str, pr: dict) -> str:
    commit = (pr.get("mergeCommit") or {}).get("oid")
    if not commit or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ArticleReleaseError("merged publication commit missing")
    _run(root, "git", "fetch", "origin", "main", "--quiet")
    base = _run(root, "git", "rev-parse", "origin/main").stdout.strip()
    if _run(root, "git", "merge-base", "--is-ancestor", commit, base, check=False).returncode:
        raise ArticleReleaseError("merged publication commit not on main")
    payload = json.loads(_run(root, "git", "show", f"{candidate}:data/payloads/{slug}.json").stdout)
    category = payload.get("category")
    if not isinstance(category, str) or not re.fullmatch(r"[a-z0-9-]+", category):
        raise ArticleReleaseError("merged article category invalid")
    paths = _version_paths(slug) + (f"article/{category}/{slug}.html",)
    if _blobs(root, commit, paths) != _blobs(root, candidate, paths) or _blobs(root, base, paths) != _blobs(root, commit, paths):
        raise ArticleReleaseError("merged publication version differs from pinned artifacts")
    _run(root, "git", "reset", "--hard", "origin/main")
    return commit


def release(root: Path, slug: str, candidate: str, *, timeout: int = 180,
            reviewer_role: str | None = None, review_id: str | None = None,
            state_dir: Path | None = None) -> str:
    """Publish only an already-validated local article commit; return main commit."""
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise ArticleReleaseError("invalid publication slug")
    if not re.fullmatch(r"[0-9a-f]{40}", candidate):
        raise ArticleReleaseError("invalid candidate commit")
    if (review_id is None) != (state_dir is None) or review_id == "":
        raise ArticleReleaseError("incomplete publication version identity")
    # Preserve the existing required status context; whose decision it records is explicit.
    actor = 'COO' if reviewer_role == 'coo' else 'CEO'
    if _run(root, "git", "status", "--porcelain").stdout.strip():
        raise ArticleReleaseError("dirty worktree: publication refused")
    if _run(root, "git", "rev-parse", "HEAD").stdout.strip() != candidate:
        raise ArticleReleaseError("candidate commit no longer checked out")
    parent = _run(root, "git", "rev-parse", candidate + "^").stdout.strip()
    _run(root, "git", "fetch", "origin", "main", "--quiet")
    base = _run(root, "git", "rev-parse", "origin/main").stdout.strip()
    if parent != base:
        raise ArticleReleaseError("main advanced: retry from a clean base")
    if review_id is not None and state_dir is not None:
        candidate, pr = _versioned_pr(root, slug, candidate, base,
                                      review_id=review_id, state_dir=state_dir, actor=actor)
        if pr.get("state") == "MERGED":
            return _already_merged(root, slug, candidate, pr)
    else:
        branch = f"article-release/{slug}-{candidate[:12]}"
        _run(root, "git", "push", "origin", f"{candidate}:refs/heads/{branch}")
        try:
            pr = _gh(root, "pr", "view", branch, "--repo", REPO,
                     "--json", "number,headRefOid")
        except ArticleReleaseError:
            _run(root, GH, "pr", "create", "--repo", REPO, "--base", "main",
                 "--head", branch, "--title", f"{actor}承認済み記事の公開：{slug}",
                 "--body", f"{actor}による当該版の公開承認・品質検査を通過した記事のみを公開。対象：{slug}。変更範囲は公開用11ファイルに限定。")
            pr = _gh(root, "pr", "view", branch, "--repo", REPO,
                     "--json", "number,headRefOid")
    if pr.get("headRefOid") != candidate:
        raise ArticleReleaseError("publication PR candidate SHA changed")
    number = int(pr["number"])
    _gh(root, "api", "-X", "POST", f"repos/{REPO}/statuses/{candidate}",
        "-f", "state=success", "-f", "context=ceo-staging-approval",
        "-f", f"description=Exact-version {actor} article approval and QA passed",
        "-f", f"target_url=https://github.com/{REPO}/pull/{number}")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        fields = "headRefOid,statusCheckRollup"
        if review_id is not None:
            fields += ",baseRefName,isCrossRepository,state,mergeCommit"
        state = _gh(root, "pr", "view", str(number), "--repo", REPO, "--json", fields)
        if review_id is not None:
            if state.get("baseRefName") != "main" or state.get("isCrossRepository") is not False:
                raise ArticleReleaseError("publication PR target changed during checks")
            if state.get("state") == "MERGED" and state.get("headRefOid") == candidate:
                return _already_merged(root, slug, candidate, state)
            if state.get("state") != "OPEN":
                raise ArticleReleaseError("publication PR no longer open")
        if state.get("headRefOid") != candidate:
            raise ArticleReleaseError("publication PR changed during checks")
        checks = [c for c in state.get("statusCheckRollup") or []
                  if c.get("name") == "change-contract"]
        if checks and all(c.get("conclusion") == "SUCCESS" for c in checks):
            break
        if any(c.get("conclusion") in {"FAILURE", "CANCELLED", "TIMED_OUT"}
               for c in checks):
            raise ArticleReleaseError("publication contract CI rejected change")
        time.sleep(3)
    else:
        raise ArticleReleaseError("publication CI did not complete before deadline")
    merged = _gh(root, "api", "-X", "PUT",
                 f"repos/{REPO}/pulls/{number}/merge",
                 "-f", f"sha={candidate}", "-f", "merge_method=squash")
    if merged.get("merged") is not True or not merged.get("sha"):
        raise ArticleReleaseError("GitHub did not confirm exact-SHA merge")
    _run(root, "git", "fetch", "origin", "main", "--quiet")
    if _run(root, "git", "rev-parse", "origin/main").stdout.strip() != merged["sha"]:
        if review_id is not None and state_dir is not None:
            return _already_merged(root, slug, candidate, {"mergeCommit": {"oid": merged["sha"]}})
        raise ArticleReleaseError("remote main changed before post-merge verification")
    _run(root, "git", "reset", "--hard", "origin/main")
    return str(merged["sha"])

