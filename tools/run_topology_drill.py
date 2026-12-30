"""PLAN 22.5 生产同构拓扑与故障切换实测演练（v0.104）。

在独立 Kiri/Docker 容器与卷上拉起 2 Agent + PG 主备流复制 + 共享卷 +
本地 OpenAI 轻量网关 + 沙箱边界，实测跨节点一致性、fail-closed、RTO/RPO、
备份恢复与模型/沙箱故障边界；绝不停止或改动既有 poc-postgres / poc-sandbox。
默认演练结束清理全部临时资源。
"""
from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import hashlib
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools.capacity_sizing import compute_sizing  # noqa: E402
import yaml  # noqa: E402

NET = "pap225-net"
IMAGE = "pap-topo225-drill:local"
PG_IMAGE = "pgvector/pgvector:pg16"
VOL_SHARED = "pap225-shared"
VOL_PG1 = "pap225-pg1-data"
VOL_PG2 = "pap225-pg2-data"
AG1 = "pap225-agent1"
AG2 = "pap225-agent2"
PG1 = "pap225-pg1"
PG2 = "pap225-pg2"
GW = "pap225-gw"
PG_RESTORE = "pap225-pg-restore"
FILES_RESTORE = "pap225-files-restore"
PW = secrets.token_hex(16)
DB_URL = f"postgresql://postgres:{PW}@pg1:5432/pap"


def run(args: list[str], timeout: int = 120, input_bytes: bytes | None = None,
        check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(args, input=input_bytes, capture_output=True, timeout=timeout)
    if check and p.returncode != 0:
        raise RuntimeError(
            f"命令失败 ({p.returncode}): {' '.join(args[:6])}\n"
            f"{p.stdout.decode('utf-8', 'ignore')[-600:]}\n"
            f"{p.stderr.decode('utf-8', 'ignore')[-600:]}")
    return p


def exec_json(container: str, *cmd: str, env: dict | None = None,
              timeout: int = 90) -> dict:
    args = ["docker", "exec"]
    for k, v in (env or {}).items():
        args += ["-e", f"{k}={v}"]
    args += [container, "python", "/drill/drill_node.py", *cmd]
    p = run(args, timeout=timeout)
    for line in p.stdout.decode("utf-8", "ignore").splitlines():
        if line.startswith("DRILL_JSON:"):
            return json.loads(line.split("DRILL_JSON:", 1)[1])
    raise RuntimeError(f"{container} {cmd} 未返回 DRILL_JSON: {p.stdout[-500:]!r}")


def orig_fp() -> dict:
    res = {}
    for name in ("poc-postgres", "poc-sandbox"):
        p = run(["docker", "inspect", "-f", "{{.Id}}|{{.State.Running}}|{{.State.StartedAt}}", name], check=False)
        res[name] = p.stdout.decode().strip() if p.returncode == 0 else "absent"
    return res


def cleanup() -> None:
    for name in (AG1, AG2, GW, PG_RESTORE, FILES_RESTORE, PG2, PG1):
        run(["docker", "rm", "-f", name], check=False)
    for v in (VOL_PG1, VOL_PG2, VOL_SHARED):
        run(["docker", "volume", "rm", "-f", v], check=False)
    run(["docker", "network", "rm", NET], check=False)


def psql_scalar(container: str, sql: str) -> str:
    p = run(["docker", "exec", container, "psql", "-U", "postgres", "-d", "pap", "-tAc", sql])
    return p.stdout.decode("utf-8").strip()


def wait_http(container: str, timeout_s: float = 90) -> None:
    deadline = time.time() + timeout_s
    probe = ("import urllib.request,sys\n"
             "for pt in (8000,7100,7000):\n"
             "    try:\n"
             "        urllib.request.urlopen(f'http://127.0.0.1:{pt}/api/health',timeout=2).read()\n"
             "        sys.exit(0)\n"
             "    except Exception: pass\n"
             "sys.exit(1)")
    while time.time() < deadline:
        p = run(["docker", "exec", container, "python", "-c", probe], check=False, timeout=15)
        if p.returncode == 0:
            return
        time.sleep(2)
    logs = run(["docker", "logs", "--tail", "40", container], check=False)
    raise RuntimeError(f"{container} HTTP 未就绪:\n{logs.stdout.decode('utf-8', 'ignore')}")


def hash_tree(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root)).replace("\\", "/")] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def run_drill(out_json: Path, out_md: Path, keep: bool = False) -> dict:
    before_orig = orig_fp()
    report = {
        "schema_version": 1,
        "date": "2026-12-30",
        "is_production_capacity_acceptance": False,
        "consistency": {},
        "fail_closed": {},
        "faults": {},
        "gpu": {"gpu_measured": False, "weight_load_status": "not_run_no_gpu",
                "note": "本机无 GPU，未实机加载 vLLM weights；容量见 sizing 测算"},
        "sizing": compute_sizing(str(ROOT / "tools/capacity/baseline_v22_1.json")),
    }
    tmp = Path(tempfile.mkdtemp(prefix="pap225-drill-"))
    try:
        run(["docker", "build", "-f", "tools/topology_drill/Dockerfile.drill",
             "-t", IMAGE, "."], timeout=300)
        run(["docker", "network", "create", NET])
        run(["docker", "volume", "create", VOL_PG1])
        run(["docker", "volume", "create", VOL_PG2])
        run(["docker", "volume", "create", VOL_SHARED])

        run(["docker", "run", "-d", "--name", PG1, "--network", NET, "--network-alias", "pg1",
             "-v", f"{VOL_PG1}:/var/lib/postgresql/data",
             "-e", "POSTGRES_USER=postgres", "-e", f"POSTGRES_PASSWORD={PW}",
             "-e", "POSTGRES_DB=pap", PG_IMAGE, "postgres",
             "-c", "max_connections=100", "-c", "wal_level=replica"])
        for _ in range(60):
            p = run(["docker", "exec", PG1, "pg_isready", "-U", "postgres", "-d", "pap"], check=False)
            if p.returncode == 0:
                break
            time.sleep(1)
        run(["docker", "exec", PG1, "bash", "-c",
             "echo 'host replication replicator 0.0.0.0/0 md5' >> /var/lib/postgresql/data/pg_hba.conf"])
        run(["docker", "exec", PG1, "psql", "-U", "postgres", "-d", "pap", "-c",
             f"CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '{PW}'; "
             "CREATE EXTENSION IF NOT EXISTS vector; SELECT pg_reload_conf();"])

        run(["docker", "run", "--rm", "--network", NET,
             "-v", f"{VOL_PG2}:/var/lib/postgresql/data",
             "-e", f"PGPASSWORD={PW}", PG_IMAGE,
             "pg_basebackup", "-h", "pg1", "-U", "replicator",
             "-D", "/var/lib/postgresql/data", "-R", "-X", "stream"], timeout=180)
        run(["docker", "run", "-d", "--name", PG2, "--network", NET,
             "-v", f"{VOL_PG2}:/var/lib/postgresql/data",
             "-e", "POSTGRES_USER=postgres", "-e", f"POSTGRES_PASSWORD={PW}",
             PG_IMAGE, "postgres", "-c", "hot_standby=on", "-c", "max_connections=100"])
        for _ in range(60):
            r = run(["docker", "exec", PG2, "psql", "-U", "postgres", "-d", "pap", "-tAc",
                     "SELECT pg_is_in_recovery()"], check=False)
            if r.returncode == 0 and r.stdout.decode().strip() == "t":
                break
            time.sleep(1)
        repl_lag = psql_scalar(PG1, "SELECT count(*) FROM pg_stat_replication")

        run(["docker", "run", "--rm", "-v", f"{VOL_SHARED}:/shared", "alpine", "sh", "-c",
             "mkdir -p /shared/work /shared/kb /shared/empty_sub && "
             "printf '%s' '{\"volume_id\":\"pap225-vol-001\"}' > /shared/.pap-shared-marker.json"])

        run(["docker", "run", "-d", "--name", GW, "--network", NET, IMAGE,
             "python", "/drill/stub_gateway.py"])

        common_env = {
            "PYTHONPATH": "/workspace",
            "STATE_BACKEND": "postgres", "USAGE_BACKEND": "postgres",
            "KB_INDEX_BACKEND": "postgres", "CHECKPOINTER": "postgres",
            "STATE_DATABASE_URL": DB_URL, "USAGE_DATABASE_URL": DB_URL, "DATABASE_URL": DB_URL,
            "MULTI_NODE_MODE": "true", "SHARED_STORAGE_ROOT": "/shared",
            "EXPECTED_SHARED_VOLUME_ID": "pap225-vol-001",
            "TOOL_WORKSPACE": "/shared/work",
            "UPLOADS_DIR": "/shared/work/uploads", "OUTPUTS_DIR": "/shared/work/outputs",
            "KB_HOME": "/shared/kb",
            "SANDBOX_URL": "http://127.0.0.1:9999", "SANDBOX_AUTH_TOKEN": "sbx-drill-token",
            "LLM_BASE_URL": "http://pap225-gw:4000/v1",
            "LLM_API_KEY": "local-gateway-token", "MODEL_NAME": "local-default",
            "MOCK_LLM": "false", "AUTH_ENABLED": "false", "SCHEDULER_ENABLED": "false",
        }
        for name in (AG1, AG2):
            args = ["docker", "run", "-d", "--name", name, "--network", NET,
                    "-v", f"{VOL_SHARED}:/shared"]
            for k, v in common_env.items():
                args += ["-e", f"{k}={v}"]
            args += [IMAGE, "python", "-m", "uvicorn", "server.main:app",
                     "--host", "0.0.0.0", "--port", "8000"]
            run(args)
        wait_http(AG1)
        wait_http(AG2)
        exec_json(AG1, "precheck")

        # 1) 跨节点一致性
        exec_json(AG1, "session_write")
        sr = exec_json(AG2, "session_read")
        report["consistency"]["session_cross_node"] = {"passed": bool(sr["ok"]), **sr}

        ap = exec_json(AG1, "approval_start")
        apr = exec_json(AG2, "approval_resume", ap.get("aid") or "missing")
        report["consistency"]["approval_cross_node"] = {
            "passed": bool(ap["ok"] and apr["ok"]),
            "start": ap, "resume": apr,
        }

        fw = exec_json(AG1, "file_write")
        fr = exec_json(AG2, "file_read", fw["sha256"])
        report["consistency"]["file_cross_node"] = {"passed": bool(fr["ok"]), "sha256": fw["sha256"]}

        exec_json(AG1, "kb_put")
        kr = exec_json(AG2, "kb_search")
        report["consistency"]["kb_cross_node"] = {"passed": bool(kr["ok"]), "snippet": kr.get("snippet", "")[:160]}

        exec_json(AG1, "sched_seed")
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(exec_json, AG1, "sched_claim")
            f2 = ex.submit(exec_json, AG2, "sched_claim")
            j1, j2 = f1.result().get("jobs", -1), f2.result().get("jobs", -1)
        sc = exec_json(AG1, "sched_count")
        report["consistency"]["scheduler_no_duplicate"] = {
            "passed": int(sc["count"]) == 1,
            "attempt_rows": sc["count"], "claimed_jobs_ag1": j1, "claimed_jobs_ag2": j2,
            "pg_streaming_replicas": int(repl_lag or "0"),
        }

        # 2) fail-closed 五类
        fc_cases = [
            ("missing_shared_marker", "missing_shared_marker",
             {"SHARED_STORAGE_ROOT": "/shared/empty_sub",
              "TOOL_WORKSPACE": "/shared/empty_sub/w", "KB_HOME": "/shared/empty_sub/k"}),
            ("local_kb_path", "local_kb_path", {"KB_HOME": "/tmp/local_kb_outside"}),
            ("sqlite_multi_node", "sqlite_multi_node", {"STATE_BACKEND": "sqlite"}),
            ("connection_budget_exceeded", "connection_budget_exceeded", {}),
            ("sandbox_token_configured", "sandbox_token_configured", {"SANDBOX_AUTH_TOKEN": ""}),
        ]
        for key, mode, extra_env in fc_cases:
            r = exec_json(AG2, "fail_closed_probe", mode, env=extra_env)
            report["fail_closed"][key] = r

        # 3) 沙箱故障 fail-closed（在 pg1 仍在线时执行）
        report["faults"]["sandbox_down_fail_closed"] = exec_json(AG2, "sandbox_fail_closed")

        # 4) 模型断供不切云端 fallback
        up = exec_json(AG2, "model_ping")
        run(["docker", "stop", GW])
        down = exec_json(AG2, "model_ping")
        run(["docker", "start", GW])
        gw_cfg = yaml.safe_load((ROOT / "gateway/litellm.production.yaml").read_text("ascii"))
        fallbacks_empty = not ((gw_cfg.get("router_settings") or {}).get("fallbacks"))
        local_only_url = common_env["LLM_BASE_URL"].startswith("http://pap225-gw")
        cloud_fallback = (not fallbacks_empty) or (not local_only_url)
        report["faults"]["model_outage_no_cloud_fallback"] = {
            "passed": bool(up["ok"] and not down["ok"] and not cloud_fallback),
            "up_ok": up["ok"], "down_ok": down["ok"],
            "cloud_fallback_used": cloud_fallback,
            "gateway_fallbacks": (gw_cfg.get("router_settings") or {}).get("fallbacks"),
        }

        # 5) Agent 单点 kill RTO / RPO
        exec_json(AG1, "insert_committed", "2")
        before_rows = int(exec_json(AG1, "committed_count")["count"])
        t0 = time.perf_counter()
        run(["docker", "kill", AG1])
        rto_a = time.perf_counter() - t0
        sr2 = exec_json(AG2, "session_read")
        after_rows = int(exec_json(AG2, "committed_count")["count"])
        rpo_a = max(0, before_rows - after_rows)
        report["faults"]["agent_kill"] = {
            "passed": bool(sr2["ok"] and rpo_a == 0),
            "rto_seconds": round(rto_a, 3), "rpo_lost_committed": rpo_a,
            "meets_reference_target": bool(rto_a <= 30 and rpo_a == 0),
            "reference_target": "RTO<=30s, RPO=0（路由/健康检查摘除外，直测存活节点接管）",
        }

        # 6) PG 主备切换 RTO / RPO（异步流复制如实记录）
        exec_json(AG2, "insert_committed", "3")
        expected_pg_rows = int(psql_scalar(PG1, "SELECT count(*) FROM drill_committed"))
        sync_names = psql_scalar(PG1, "SHOW synchronous_standby_names")
        rep_mode = "sync" if sync_names else "async"
        t0 = time.perf_counter()
        run(["docker", "kill", PG1])
        run(["docker", "exec", "-u", "postgres", PG2, "pg_ctl", "promote", "-D", "/var/lib/postgresql/data"], timeout=30)
        promoted = False
        deadline = time.time() + 120
        while time.time() < deadline:
            r = run(["docker", "exec", PG2, "psql", "-U", "postgres", "-d", "pap",
                     "-tAc", "SELECT NOT pg_is_in_recovery()"], check=False)
            if r.returncode == 0 and r.stdout.decode().strip() == "t":
                promoted = True
                break
            time.sleep(0.5)
        rto_pg = time.perf_counter() - t0
        psql_scalar(PG2, "INSERT INTO drill_committed (tag) VALUES ('after-promote-write')")
        present_pg_rows = int(psql_scalar(PG2, "SELECT count(*) FROM drill_committed WHERE tag <> 'after-promote-write'"))
        rpo_pg = max(0, expected_pg_rows - present_pg_rows)
        report["faults"]["pg_failover"] = {
            "passed": bool(promoted and rpo_pg == 0),
            "rto_seconds": round(rto_pg, 3), "replication_mode": rep_mode,
            "rpo_lost_committed": rpo_pg,
            "expected_committed_rows": expected_pg_rows, "present_committed_rows": present_pg_rows,
            "meets_reference_target": bool(rto_pg <= 120 and rpo_pg == 0),
            "reference_target": "RTO<=120s, RPO=0（默认异步流复制，实测为准）",
        }

        # 7) 备份 + 文件 manifest 恢复到全新空环境
        dump = run(["docker", "exec", PG2, "pg_dump", "-U", "postgres", "--clean", "--if-exists", "pap"],
                   timeout=120).stdout
        approvals_src = int(psql_scalar(PG2, "SELECT count(*) FROM approvals"))
        run(["docker", "run", "-d", "--name", PG_RESTORE,
             "-e", "POSTGRES_USER=postgres", "-e", f"POSTGRES_PASSWORD={PW}",
             "-e", "POSTGRES_DB=pap", PG_IMAGE])
        for _ in range(60):
            r = run(["docker", "exec", PG_RESTORE, "pg_isready", "-U", "postgres", "-d", "pap"], check=False)
            if r.returncode == 0:
                break
            time.sleep(1)
        run(["docker", "exec", "-i", PG_RESTORE, "psql", "-U", "postgres", "-d", "pap",
             "-v", "ON_ERROR_STOP=1"], timeout=120, input_bytes=dump)
        restored_committed = int(psql_scalar(PG_RESTORE, "SELECT count(*) FROM drill_committed WHERE tag <> 'after-promote-write'"))
        restored_approvals = int(psql_scalar(PG_RESTORE, "SELECT count(*) FROM approvals"))

        run(["docker", "cp", f"{AG2}:/shared/work", str(tmp / "work_backup")])
        run(["docker", "cp", f"{AG2}:/shared/kb", str(tmp / "kb_backup")])
        manifest = {"work": hash_tree(tmp / "work_backup"), "kb": hash_tree(tmp / "kb_backup")}
        (tmp / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        run(["docker", "run", "-d", "--name", FILES_RESTORE, IMAGE, "sleep", "300"])
        run(["docker", "exec", FILES_RESTORE, "mkdir", "-p", "/restore"])
        run(["docker", "cp", str(tmp / "work_backup"), f"{FILES_RESTORE}:/restore/work"])
        run(["docker", "cp", str(tmp / "kb_backup"), f"{FILES_RESTORE}:/restore/kb"])
        run(["docker", "cp", str(tmp / "manifest.json"), f"{FILES_RESTORE}:/restore/manifest.json"])
        verify_py = (
            "import json,hashlib,pathlib;"
            "m=json.loads(pathlib.Path('/restore/manifest.json').read_text());"
            "calc=lambda d:{str(p.relative_to(d)).replace(chr(92),'/'):hashlib.sha256(p.read_bytes()).hexdigest()"
            " for p in sorted(pathlib.Path(d).rglob('*')) if p.is_file()};"
            "print('MATCH',calc('/restore/work')==m['work'] and calc('/restore/kb')==m['kb'])"
        )
        vp = run(["docker", "exec", FILES_RESTORE, "python", "-c", verify_py])
        files_ok = "MATCH True" in vp.stdout.decode("utf-8")
        db_ok = (restored_committed == present_pg_rows and restored_approvals == approvals_src)
        report["faults"]["backup_restore"] = {
            "passed": bool(files_ok and db_ok),
            "files_verified": files_ok, "database_rows_verified": db_ok,
            "file_count": sum(len(v) for v in manifest.values()),
            "restored_approvals": restored_approvals, "source_approvals": approvals_src,
        }

        report["original_containers_untouched"] = (orig_fp() == before_orig)
        checks = ([v["passed"] for v in report["consistency"].values()]
                  + [v["passed"] for v in report["fail_closed"].values()]
                  + [v["passed"] for v in report["faults"].values()]
                  + [report["original_containers_untouched"]])
        report["summary"] = {
            "all_required_passed": all(checks),
            "consistency_passed": sum(v["passed"] for v in report["consistency"].values()),
            "fail_closed_passed": sum(v["passed"] for v in report["fail_closed"].values()),
            "faults_passed": sum(v["passed"] for v in report["faults"].values()),
            "note": "本机单宿主容器模拟演练，非生产采购或生产容量验收（is_production_capacity_acceptance=false）",
        }
    finally:
        if not keep:
            cleanup()
            shutil.rmtree(tmp, ignore_errors=True)

    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md = [
        "# PLAN 22.5 生产同构拓扑与故障演练实测（2026-12-30，v0.104）",
        "",
        f"- 全部必需项通过：`{report['summary']['all_required_passed']}`",
        "- `is_production_capacity_acceptance`: `false`（本机单宿主 Kiri 容器演练，非生产容量验收）",
        f"- 原运行容器 `poc-postgres` / `poc-sandbox` 未改动：`{report['original_containers_untouched']}`",
        f"- GPU：`gpu_measured=false`，`weight_load_status=not_run_no_gpu`",
        "",
        "## 跨节点一致性",
        "",
        "| 项 | 通过 |", "|---|---|",
    ]
    md += [f"| {k} | {v['passed']} |" for k, v in report["consistency"].items()]
    md += ["", "## Fail-closed", "", "| 项 | 通过 |", "|---|---|"]
    md += [f"| {k} | {v['passed']} |" for k, v in report["fail_closed"].items()]
    md += ["", "## 故障切换与恢复（实测 RTO / RPO）", "", "```json",
           json.dumps(report["faults"], ensure_ascii=False, indent=2), "```", ""]
    out_md.write_text("\n".join(md), encoding="utf-8")
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--out-json", default="docs/reviews/2026-12-30-plan-22.5-topology-sizing.json")
    ap.add_argument("--out-md", default="docs/reviews/2026-12-30-plan-22.5-topology-sizing.md")
    args = ap.parse_args()
    if args.run:
        rep = run_drill(ROOT / args.out_json, ROOT / args.out_md, args.keep)
        print(json.dumps(rep["summary"], ensure_ascii=False))
        sys.exit(0 if rep["summary"]["all_required_passed"] else 2)
