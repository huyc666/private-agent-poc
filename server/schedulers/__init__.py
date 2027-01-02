"""server.schedulers 兼容 facade（v0.68）；仅重导出。"""

from .._facade import install_facade

EXPORTS: dict[str, tuple[str, ...]] = {
    "schema": (
        "ATTEMPT_CAPACITY", "ATTEMPT_TRIM_RATIO", "MIN_INTERVAL_SECONDS", "RUN_LEASE_TTL",
        "SCHED_LOOP_INTERVAL", "STALE_RUNNING_GRACE", "_SCHED_LOCK", "_connect", "_ensure_columns",
        "_ensure_schema",
    ),
    "runtime": (
        "_GATE", "_GATE_LIMIT", "_GATE_LOOP", "_LOOP_TASK", "_TASKS", "_dispatch", "_gate",
        "_run_gated", "_task_done", "dispatch_upload_event", "is_running", "multi_worker",
        "scheduler_loop", "start_loop", "stop_loop",
    ),
    "claims": (
        "_acquire_run", "_audit_failure", "_claim_common", "_definition_dept_ok", "_event_vars",
        "_finish_attempt", "_has_legacy_stale", "_heartbeat_run", "_heartbeat_run_at",
        "_insert_attempt", "_job", "_load_for_claim", "_release_run", "_resolve_creator",
        "_trim_attempts", "on_file_uploaded", "process_due", "recover_orphaned_runs",
        "sweep_stale_running",
    ),
    "store": (
        "_context_identity", "_fmt_ts", "_params_summary", "_visible_schedules",
        "admin_list_attempts", "admin_list_schedules", "create_schedule", "delete_schedule",
        "list_schedules", "list_trigger_attempts",
    ),
    "executor": (
        "execute_job",
    ),
}

install_facade(__name__, EXPORTS)
