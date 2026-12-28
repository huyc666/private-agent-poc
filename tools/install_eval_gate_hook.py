"""Install or uninstall the optional combined pre-push + Agent eval gate hook."""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MARKER = "PAP 21.5 eval gate"


def _resolve_hooks_dir(hooks_dir: Path | None) -> Path:
    if hooks_dir is not None:
        return Path(hooks_dir)
    out = subprocess.run(
        ["git", "rev-parse", "--git-path", "hooks"],
        cwd=ROOT, check=True, capture_output=True, text=True).stdout.strip()
    p = Path(out)
    return p if p.is_absolute() else (ROOT / p)


def _write_lf(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(text.replace("\r\n", "\n"))
    try:
        os.chmod(path, 0o755)
    except OSError:
        pass


def install_hook(hooks_dir: Path | None = None) -> Path:
    hdir = _resolve_hooks_dir(hooks_dir)
    hdir.mkdir(parents=True, exist_ok=True)
    src_eval = (ROOT / "tools/hooks/pre-push-eval").read_text(encoding="utf-8")
    _write_lf(hdir / "pre-push-eval", src_eval)

    target = hdir / "pre-push"
    backup = hdir / "pre-push.bak"
    if target.exists():
        cur = target.read_text(encoding="utf-8")
        if MARKER not in cur:
            if not backup.exists():
                _write_lf(backup, cur)
    parts = [
        "#!/bin/sh",
        f"# >>> {MARKER} (managed by tools/install_eval_gate_hook.py)",
        'HOOK_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)',
        'if [ -f "$HOOK_DIR/pre-push.bak" ]; then',
        '  sh "$HOOK_DIR/pre-push.bak" "$@" || exit $?',
        "fi",
        'sh "$HOOK_DIR/pre-push-eval" || exit $?',
        "exit 0",
        f"# <<< {MARKER}",
        "",
    ]
    _write_lf(target, "\n".join(parts))
    return target


def uninstall_hook(hooks_dir: Path | None = None) -> Path:
    hdir = _resolve_hooks_dir(hooks_dir)
    target = hdir / "pre-push"
    backup = hdir / "pre-push.bak"
    if backup.exists():
        _write_lf(target, backup.read_text(encoding="utf-8"))
        backup.unlink()
    elif target.exists() and MARKER in target.read_text(encoding="utf-8"):
        target.unlink()
    pe = hdir / "pre-push-eval"
    if pe.exists():
        pe.unlink()
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="安装/卸载组合 pre-push 评测门禁钩子")
    parser.add_argument("--hooks-dir", default="", help="覆盖 hooks 目录（默认 git rev-parse --git-path hooks）")
    parser.add_argument("--uninstall", action="store_true", help="恢复原 pre-push 并移除评测门禁钩子")
    args = parser.parse_args(argv)
    hdir = Path(args.hooks_dir) if args.hooks_dir else None
    path = uninstall_hook(hdir) if args.uninstall else install_hook(hdir)
    print(("uninstalled at " if args.uninstall else "installed at ") + str(path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
