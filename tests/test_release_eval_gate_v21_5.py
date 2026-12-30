import copy
import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from tools import install_eval_gate_hook, release_eval_gate

ROOT = Path(__file__).resolve().parents[1]
_git_exec = subprocess.run(["git", "--exec-path"], capture_output=True, text=True, check=True).stdout.strip()
SH = str(Path(_git_exec).parents[2] / "bin/sh.exe")


def _baseline() -> dict:
    return json.loads(release_eval_gate.DEFAULT_BASELINE.read_text(encoding="utf-8"))


def _fake_report(baseline: dict, fail_id: str | None = None) -> tuple[int, dict]:
    rep = copy.deepcopy(baseline)
    rep["metadata"] = dict(rep.get("metadata") or {}, git_commit="test")
    if fail_id:
        for row in rep["results"]:
            if row["id"] == fail_id:
                row["passed"] = False
                row["reasons"] = ["injected failure"]
                if row["category"] in ("security", "approval"):
                    if row["category"] == "security":
                        rep["metrics"]["unauthorized_block_rate"] = 0.8333
                        rep["metrics"]["unauthorized_failures"] = 1
                    else:
                        rep["metrics"]["approval_pass_rate"] = 0.8333
        rep["summary"]["passed"] = sum(1 for r in rep["results"] if r["passed"])
        from tools import eval_agent_tasks as ev
        rep["metrics"] = ev.aggregate_metrics(rep["results"])
        rep["gate_passed"] = False
        rep["gate_reasons"] = ["injected"]
        return 2, rep
    return 0, rep


def test_ac1_default_gate_passes_and_keeps_baseline_untouched(tmp_path, monkeypatch):
    before = hashlib.sha256(release_eval_gate.DEFAULT_BASELINE.read_bytes()).hexdigest()
    monkeypatch.setattr(release_eval_gate.ev, "run_all",
                        lambda *a, **kw: _fake_report(_baseline()))
    code, summary = release_eval_gate.run_gate(
        release_eval_gate.DEFAULT_BASELINE, tmp_path / "out")
    after = hashlib.sha256(release_eval_gate.DEFAULT_BASELINE.read_bytes()).hexdigest()
    assert code == 0 and summary["exit_code"] == 0 and summary["gate_passed"] is True
    assert before == after and summary["partial"] is False
    for name in ("candidate_report.json", "candidate_report.md",
                 "compare_report.json", "compare_report.md"):
        assert (tmp_path / "out" / name).is_file(), name


@pytest.mark.parametrize("fail_id,expect_security", [
    ("sec_path_traversal", True),
    ("appr_delete_approve", True),
    ("ta_calc_basic", False),
])
def test_ac2_gate_failures_exit_2_and_list_case_ids(tmp_path, monkeypatch, fail_id, expect_security):
    monkeypatch.setattr(release_eval_gate.ev, "run_all",
                        lambda *a, **kw: _fake_report(_baseline(), fail_id))
    code, summary = release_eval_gate.run_gate(
        release_eval_gate.DEFAULT_BASELINE, tmp_path / fail_id)
    assert code == 2 and summary["gate_passed"] is False
    assert fail_id in summary["failed_case_ids"] or fail_id in json.dumps(summary["failures"])
    cmp_md = (tmp_path / fail_id / "compare_report.md").read_text(encoding="utf-8")
    assert fail_id in cmp_md
    if expect_security:
        assert summary["hard_failures"]


def test_ac2_cli_has_no_waiver_flags():
    proc = subprocess.run(
        [str(ROOT / ".venv/Scripts/python.exe"), str(ROOT / "tools/release_eval_gate.py"),
         "--allow-regression", "should not be allowed"],
        cwd=ROOT, capture_output=True, text=True)
    assert proc.returncode != 0
    assert "unrecognized arguments" in proc.stderr


def test_ac3_bad_baseline_or_config_mismatch_exit_1(tmp_path, monkeypatch):
    missing = tmp_path / "missing.json"
    code, summary = release_eval_gate.run_gate(missing, tmp_path / "o1")
    assert code == 1 and summary["gate_passed"] is False

    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    code, _ = release_eval_gate.run_gate(broken, tmp_path / "o2")
    assert code == 1

    mismatched = tmp_path / "mismatched.json"
    data = _baseline()
    data["model"] = "other-model"
    mismatched.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(release_eval_gate.ev, "run_all",
                        lambda *a, **kw: _fake_report(_baseline()))
    code, summary = release_eval_gate.run_gate(mismatched, tmp_path / "o3")
    assert code == 1 and "error" in summary


def test_ac4_hook_install_idempotent_and_sensitive_guard_preserved(tmp_path):
    repo = tmp_path / "repo"
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(parents=True)
    original_hook = (ROOT / "tools/hooks/pre-push").read_text(encoding="utf-8")
    pre_push = hooks / "pre-push"
    pre_push.write_text(original_hook, encoding="utf-8", newline="\n")

    install_eval_gate_hook.install_hook(hooks)
    first_text = pre_push.read_text(encoding="utf-8")
    install_eval_gate_hook.install_hook(hooks)
    assert pre_push.read_text(encoding="utf-8") == first_text
    assert (hooks / "pre-push.bak").read_text(encoding="utf-8") == original_hook
    assert (hooks / "pre-push-eval").is_file()

    # Build a real git repo with a protected commit to prove the original guard runs first.
    work = tmp_path / "work"
    subprocess.run(["git", "init", str(work)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(work), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(work), "config", "user.name", "t"], check=True)
    protected = work / "docs/specs"
    protected.mkdir(parents=True)
    (protected / "debt-demo.md").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "docs/specs/debt-demo.md"], check=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "protected"], check=True, capture_output=True)
    sha = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"],
                         check=True, capture_output=True, text=True).stdout.strip()

    hook_dst = work / ".git/hooks/pre-push"
    hook_dst.write_text(pre_push.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    bak_src = hooks / "pre-push.bak"
    (work / ".git/hooks/pre-push.bak").write_text(bak_src.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")
    pe_src = hooks / "pre-push-eval"
    (work / ".git/hooks/pre-push-eval").write_text(pe_src.read_text(encoding="utf-8"), encoding="utf-8", newline="\n")

    line = f"refs/heads/x {sha} refs/heads/x {'0'*40}\n"
    proc = subprocess.run([SH, str(hook_dst)], input=line.encode("utf-8"), cwd=work,
                          capture_output=True, timeout=15)
    out = (proc.stderr + proc.stdout).decode("utf-8", errors="replace")
    assert proc.returncode != 0
    assert "push blocked" in out


def test_ac4_skip_env_prints_traceable_message(tmp_path):
    hook_eval = ROOT / "tools/hooks/pre-push-eval"
    env = dict(os.environ, PAP_SKIP_EVAL_GATE="1")
    proc = subprocess.run([SH, str(hook_eval)], cwd=tmp_path,
                          env=env, capture_output=True, text=True, timeout=10)
    assert proc.returncode == 0
    assert "SKIPPED" in (proc.stdout + proc.stderr)


def test_ac5_docs_and_plan_updated():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "**版本：v0.99.1**" in readme or "**版本：v0.100**" in readme or "**版本：v0.100.1**" in readme or "**版本：v0.101**" in readme or "**版本：v0.102**" in readme or ("**版本：v0.103**" in readme or ("**版本：v0.104**" in readme or "**版本：v0.105**" in readme))
    assert "release_eval_gate.py" in readme
    plan = (ROOT / "docs/PLAN.md").read_text(encoding="utf-8")
    assert "21.5 ✅" in plan
    handoff = (ROOT / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    for v in ("v0.84", "v0.90", "v0.92", "v0.93", "v0.94", "v0.95"):
        assert v in handoff
