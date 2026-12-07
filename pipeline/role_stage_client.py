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
        raise RoleStageFailure(f'{role} exceeded its 15-minute limit',details={'interrupted':True}) from exc
    except BaseException:
        _stop(process,force=True)
        process.communicate()
        raise
    try:
        message = json.loads(stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise RoleStageFailure(f'{role} did not return a process receipt ({process.returncode})',details={'interrupted':True}) from exc
    if not isinstance(message,dict) or not isinstance(message.get('ok'),bool) or (message.get('result') is not None and not isinstance(message['result'],dict)):
        raise RoleStageFailure(f'{role} returned an invalid process receipt',details={'interrupted':True})
    if process.returncode or message.get('ok') is not True:
        raise RoleStageFailure(str(message.get('error', 'role stage failed')),
                               details={**(message.get('result') or {}),
                                        'error_type': message.get('error_type'),
                                        **({'interrupted':True} if process.returncode and message.get('ok') is True else {})})
    return message.get('result') or {}


def _failure_context(role,slug,request):
    from growth_recovery import ROLE_FAILURE_ROUTES,role_job_identity,role_failure_snapshot
    if role not in ROLE_FAILURE_ROUTES:
        return None
    identity=role_job_identity(role,slug,request)
    if not identity and role!='planning':
        return None
    # Job state only; business artifacts remain owned by the role process.
    return identity,role_failure_snapshot(identity)


def _record_interruption(role,context,error,request):
    if context is None:
        return
    slug,before=context
    if before and before.get('source')!='runtime' and role!='product':
        return
    # Reuse the existing state-recovery entrypoint. No stage is re-executed,
    # and no new role process type or scheduler is introduced.
    try:
        receipt=_collect(_start('recovery',slug,False),'recovery',{
            'interrupted_role':role,'reason':str(error),'before':before,
            'original_request':request or {}})
        if isinstance(error,RoleStageFailure):
            error.details['failure_disposition']=receipt.get('failure_disposition')
    except Exception as failure_error:
        if isinstance(error,RoleStageFailure):
            error.details['failure_persistence_error']=str(failure_error)
        else:
            # A shutdown still propagates; retain the failure on stderr.
            print(f'Interrupted role state persistence failed: {failure_error}',file=sys.stderr)


def _execute_with_failure(role,context,request,operation):
    """One process-failure boundary for both serial and parallel dispatch."""
    try:
        return operation()
    except OSError as exc:
        failure=RoleStageFailure(f'{role} process unavailable: {exc}',details={'interrupted':True})
        _record_interruption(role,context,failure,request)
        raise failure from exc
    except RoleStageFailure as exc:
        if exc.details.get('interrupted') or exc.details.get('failure_persistence_error'):
            _record_interruption(role,context,exc,request)
        raise
    except (KeyboardInterrupt,SystemExit) as exc:
        _record_interruption(role,context,exc,request)
        raise



def execute_role(role: str, slug: str = '', *, cache_only: bool = False, request: dict | None = None) -> dict:
    if role not in {'writer', 'reviewer', 'review_reset', 'product', 'inspect', 'designer', 'publish', 'postpublish', 'ceo_reconcile', 'planning', 'planning_commit', 'fresh_create', 'product_hold_recheck', 'quality_control_recovery', 'product_qa_disposition', 'already_published', 'slot_compensation', 'recovery', 'report', 'state_queue', 'scheduler', 'legacy_admit', 'legacy_replan', 'ceo_replan', 'legacy_precheck', 'legacy_review_finish'}:
        raise RoleStageFailure('unrecognized role')
    if slug and ('/' in slug or slug.startswith('.')):
        raise RoleStageFailure('invalid job identity')
    context=_failure_context(role,slug,request)
    return _execute_with_failure(role,context,request,
        lambda:_collect(_start(role,slug,cache_only),role,request))


def execute_product_batch(primary, secondary, *, cache_only=False):
    """Run distinct Product-only subprocesses. Only the primary propagates failure."""
    from concurrent.futures import ThreadPoolExecutor

    from uuid import uuid4
    roles = {primary: {}}
    for slug, revision in secondary:
        if len(roles) >= PRODUCT_BATCH_LIMIT:
            break
        if slug and revision and '/' not in slug and not slug.startswith('.'):
            roles.setdefault(slug, {'parallel_recovery_revision': revision,'parallel_attempt_id':uuid4().hex})
    results = {}
    processes = {}
    futures = {}
    workers = ThreadPoolExecutor(max_workers=PRODUCT_BATCH_LIMIT)
    try:
        for slug, request in roles.items():
            context=_failure_context('product',slug,request)
            try:
                process=_execute_with_failure('product',context,request,
                    lambda:_start('product',slug,cache_only))
            except RoleStageFailure as exc:
                results[slug]=exc
                continue
            processes[slug]=process
            futures[slug]=workers.submit(_execute_with_failure,'product',context,request,
                lambda proc=process,req=request:_collect(proc,'product',req))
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
