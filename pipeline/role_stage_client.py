"""Launch the owning role in an isolated process. Runtime does not open artifacts."""
from __future__ import annotations
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

class RoleStageFailure(RuntimeError):
    def __init__(self, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.details = details or {}


PRODUCT_BATCH_LIMIT = 3


def _start(role, slug, cache_only):
    argv = [sys.executable, str(ROOT / 'pipeline' / 'role_stage_exec.py'), '--role', role]
    if slug:
        argv += ['--slug', slug]
    if cache_only:
        argv += ['--cache-only']
    return subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, cwd=ROOT,
                            start_new_session=True)


def _stop(process, *, force=False):
    if force or process.poll() is None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _collect(process, role, request):
    try:
        stdout, _stderr = process.communicate(
            input=json.dumps(request or {}, ensure_ascii=False), timeout=900)
    except subprocess.TimeoutExpired as exc:
        # The role leader may already have exited while its children still own
        # the pipes. Kill the entire isolated group on timeout, as before.
        _stop(process, force=True)
        process.communicate()
        raise RoleStageFailure(f'{role} exceeded its 15-minute limit') from exc
    except BaseException:
        _stop(process)
        process.communicate()
        raise
    try:
        message = json.loads(stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RoleStageFailure(f'{role} did not return a process receipt ({process.returncode})') from exc
    if process.returncode or message.get('ok') is not True:
        raise RoleStageFailure(str(message.get('error', 'role stage failed')),
                               details={**(message.get('result') or {}),
                                        'error_type': message.get('error_type')})
    return message.get('result') or {}


def execute_role(role: str, slug: str = '', *, cache_only: bool = False, request: dict | None = None) -> dict:
    if role not in {'writer', 'reviewer', 'review_reset', 'product', 'inspect', 'designer', 'publish', 'postpublish', 'ceo_reconcile', 'planning', 'planning_commit', 'fresh_create', 'product_hold_recheck', 'quality_control_recovery', 'product_qa_disposition', 'already_published', 'slot_compensation', 'recovery', 'report', 'state_queue', 'scheduler', 'legacy_admit', 'legacy_replan', 'ceo_replan', 'legacy_precheck', 'legacy_review_finish'}:
        raise RoleStageFailure('unrecognized role')
    if slug and ('/' in slug or slug.startswith('.')):
        raise RoleStageFailure('invalid job identity')
    try:
        return _collect(_start(role, slug, cache_only), role, request)
    except OSError as exc:
        raise RoleStageFailure(f'{role} process unavailable: {exc}') from exc


def execute_product_batch(primary, secondary, *, cache_only=False):
    """Run distinct Product-only subprocesses. Only the primary propagates failure."""
    from concurrent.futures import ThreadPoolExecutor

    roles = {primary: {}}
    for slug, revision in secondary:
        if len(roles) >= PRODUCT_BATCH_LIMIT:
            break
        if slug and revision and '/' not in slug and not slug.startswith('.'):
            roles.setdefault(slug, {'parallel_recovery_revision': revision})
    results = {}
    processes = {}
    futures = {}
    workers = ThreadPoolExecutor(max_workers=PRODUCT_BATCH_LIMIT)
    try:
        for slug, request in roles.items():
            try:
                processes[slug] = _start('product', slug, cache_only)
            except OSError as exc:
                results[slug] = RoleStageFailure(f'product process unavailable: {exc}')
                continue
            futures[slug] = workers.submit(_collect, processes[slug], 'product', request)
        for slug, future in futures.items():
            try:
                results[slug] = future.result()
            except (RoleStageFailure, OSError) as exc:
                results[slug] = exc
    except BaseException:
        for slug, process in processes.items():
            future = futures.get(slug)
            if future is None or not future.done():
                _stop(process, force=True)
        raise
    finally:
        workers.shutdown(wait=True)
        for process in processes.values():
            process.wait()
    return results
