"""server.schedulers 兼容 facade（v0.68）；仅重导出。"""
import importlib
import sys
import types

from .claims import (
    _acquire_run, _audit_failure, _claim_common, _definition_dept_ok, _event_vars, _finish_attempt,
    _has_legacy_stale, _heartbeat_run, _heartbeat_run_at, _insert_attempt, _job,
    _load_for_claim, _release_run, _resolve_creator, _trim_attempts, on_file_uploaded,
    process_due, recover_orphaned_runs, sweep_stale_running
)
from .executor import (
    execute_job
)
from .runtime import (
    _LOOP_TASK, _TASKS, _dispatch, _task_done, dispatch_upload_event,
    is_running, multi_worker, scheduler_loop, start_loop, stop_loop
)
from .schema import (
    ATTEMPT_CAPACITY, ATTEMPT_TRIM_RATIO, MIN_INTERVAL_SECONDS, RUN_LEASE_TTL, SCHED_LOOP_INTERVAL,
    STALE_RUNNING_GRACE, _SCHED_LOCK, _connect, _ensure_columns, _ensure_schema
)
from .store import (
    _context_identity, _fmt_ts, _params_summary, _visible_schedules, create_schedule,
    delete_schedule, list_schedules, list_trigger_attempts,
    admin_list_schedules, admin_list_attempts
)
from .schema import MIN_INTERVAL_SECONDS, SCHED_LOOP_INTERVAL, STALE_RUNNING_GRACE, RUN_LEASE_TTL, ATTEMPT_CAPACITY, ATTEMPT_TRIM_RATIO, _SCHED_LOCK, _connect, _ensure_columns, _ensure_schema
from .store import _context_identity, create_schedule, delete_schedule, _visible_schedules, _fmt_ts, _params_summary, list_schedules, list_trigger_attempts
from .claims import _resolve_creator, _definition_dept_ok, _load_for_claim, _event_vars, _job, _insert_attempt, _trim_attempts, _claim_common, process_due, on_file_uploaded, sweep_stale_running, recover_orphaned_runs, _has_legacy_stale
from .executor import execute_job
from .runtime import _TASKS, _LOOP_TASK, dispatch_upload_event, multi_worker, is_running, scheduler_loop, start_loop, stop_loop

_OWNERS = {
    "ATTEMPT_CAPACITY": "schema",
    "ATTEMPT_TRIM_RATIO": "schema",
    "MIN_INTERVAL_SECONDS": "schema",
    "RUN_LEASE_TTL": "schema",
    "SCHED_LOOP_INTERVAL": "schema",
    "STALE_RUNNING_GRACE": "schema",
    "_GATE": "runtime",
    "_GATE_LIMIT": "runtime",
    "_GATE_LOOP": "runtime",
    "_LOOP_TASK": "runtime",
    "_SCHED_LOCK": "schema",
    "_TASKS": "runtime",
    "_acquire_run": "claims",
    "_audit_failure": "claims",
    "_claim_common": "claims",
    "_connect": "schema",
    "_context_identity": "store",
    "_definition_dept_ok": "claims",
    "_dispatch": "runtime",
    "_ensure_columns": "schema",
    "_ensure_schema": "schema",
    "_event_vars": "claims",
    "_finish_attempt": "claims",
    "_fmt_ts": "store",
    "_gate": "runtime",
    "_has_legacy_stale": "claims",
    "_heartbeat_run": "claims",
    "_heartbeat_run_at": "claims",
    "_insert_attempt": "claims",
    "_job": "claims",
    "_load_for_claim": "claims",
    "_params_summary": "store",
    "_release_run": "claims",
    "_resolve_creator": "claims",
    "_run_gated": "runtime",
    "_task_done": "runtime",
    "_trim_attempts": "claims",
    "_visible_schedules": "store",
    "admin_list_attempts": "store",
    "admin_list_schedules": "store",
    "create_schedule": "store",
    "delete_schedule": "store",
    "dispatch_upload_event": "runtime",
    "execute_job": "executor",
    "is_running": "runtime",
    "list_schedules": "store",
    "list_trigger_attempts": "store",
    "multi_worker": "runtime",
    "on_file_uploaded": "claims",
    "process_due": "claims",
    "recover_orphaned_runs": "claims",
    "scheduler_loop": "runtime",
    "start_loop": "runtime",
    "stop_loop": "runtime",
    "sweep_stale_running": "claims",
}

class _FacadeModule(types.ModuleType):
    def __getattribute__(self, name):
        owners = types.ModuleType.__getattribute__(self, "_OWNERS")
        owner = owners.get(name)
        if owner:
            mod = importlib.import_module(f"server.schedulers.{owner}")
            return getattr(mod, name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name, value):
        owner = _OWNERS.get(name)
        if owner:
            mod = importlib.import_module(f"server.schedulers.{owner}")
            setattr(mod, name, value)
        elif not name.startswith('__'):
            for mod_name in ('claims', 'executor', 'runtime', 'schema', 'store'):
                mod = importlib.import_module(f"server.schedulers.{mod_name}")
                if name in vars(mod):
                    setattr(mod, name, value)
        super().__setattr__(name, value)

sys.modules[__name__].__class__ = _FacadeModule
