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


def _versioned_pr(root: Path, slug: str, candidate: str, base: str, *,
                  review_id: str, state_dir: Path, actor: str) -> tuple[str, dict]:
    """Durably pin approved content; reuse its one branch across transient retries.

    The caller holds PublishGate. Only a candidate pinned before push can be
    reused or replaced. A remote branch with an unrecognized head fails closed.
    """
    paths = _version_paths(slug)
    blobs = _blobs(root, candidate, paths)
    identity = {"review_id": review_id, "slug": slug, "actor": actor, "blobs": blobs}
    key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    branch = f"article-release/{slug}-v{key[:24]}"
    file = state_dir / f"{key}.json"
    if file.exists():
        try:
            pin = json.loads(file.read_text())
        except (OSError, ValueError) as exc:
            raise ArticleReleaseError("publication pin unreadable; refusing a replacement") from exc
        if pin.get("identity") != identity or not isinstance(pin.get("candidates"), dict):
            raise ArticleReleaseError("publication pin identity changed")
    else:
        pin = {"identity": identity, "candidates": {}}
    # Record the candidate before any remote mutation, so an interrupted
    # push/create can be distinguished from an unrecognized remote head.
    pin["candidates"][candidate] = base
    _write_pin(file, pin)
    prs = _gh(root, "pr", "list", "--repo", REPO, "--head", branch, "--state", "all",
              "--limit", "10", "--json", "number,headRefOid,state,mergeCommit,baseRefName,isCrossRepository")
    if not isinstance(prs, list) or len(prs) > 1:
        raise ArticleReleaseError("publication version has ambiguous PR history")
    pr = prs[0] if prs else None
    if pr:
        if pr.get("baseRefName") != "main" or pr.get("isCrossRepository") is not False:
            raise ArticleReleaseError("publication PR target changed")
        prior = pr.get("headRefOid")
        if prior not in pin["candidates"]:
            raise ArticleReleaseError("publication PR head was not pinned")
        if pr.get("state") == "MERGED":
            return prior, pr
        if pr.get("state") != "OPEN":
            raise ArticleReleaseError("publication version PR was closed; not reopened")
    ref = f"refs/heads/{branch}"
    rows = _run(root, "git", "ls-remote", "--heads", "origin", ref).stdout.splitlines()
    if len(rows) > 1:
        raise ArticleReleaseError("publication branch identity ambiguous")
    remote = rows[0].split()[0] if rows else None
    if remote:
        if remote not in pin["candidates"] or (pr and remote != prior):
            raise ArticleReleaseError("publication branch head was not pinned")
        _run(root, "git", "fetch", "origin", ref, "--quiet")
        if (_run(root, "git", "rev-parse", remote + "^").stdout.strip() != pin["candidates"][remote]
                or _blobs(root, remote, paths) != blobs):
            raise ArticleReleaseError("pinned publication artifact changed")
        if pin["candidates"][remote] == base:
            candidate = remote  # resume exact prior candidate (including its HTML)
        else:
            # A genuine main advance requires rebasing shared catalog data.
            # Keep the same PR; CAS permits replacing only our known old head.
            _run(root, "git", "push", f"--force-with-lease={ref}:{remote}",
                 "origin", f"{candidate}:{ref}")
    else:
        if pr:
            raise ArticleReleaseError("open publication PR lost its branch")
        _run(root, "git", "push", "origin", f"{candidate}:{ref}")
    if not pr:
        _run(root, GH, "pr", "create", "--repo", REPO, "--base", "main",
             "--head", branch, "--title", f"{actor}承認済み記事の公開：{slug}",
             "--body", f"{actor}による当該版の公開承認・品質検査を通過した記事のみを公開。対象：{slug}。")
    pr = _gh(root, "pr", "view", branch, "--repo", REPO,
             "--json", "number,headRefOid,state,mergeCommit,baseRefName,isCrossRepository")
    if (pr.get("headRefOid") != candidate or pr.get("state") not in {"OPEN", "MERGED"}
            or pr.get("baseRefName") != "main" or pr.get("isCrossRepository") is not False):
        raise ArticleReleaseError("publication PR changed during preparation")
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

