"""主工作树扫描助手回归：嵌套 git 工作树不参与「唯一源文件」断言。"""
from __future__ import annotations

from pathlib import Path

from tests.source_tree import main_worktree_files


def _touch(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_main_worktree_files_skips_nested_git_worktree(tmp_path):
    _touch(tmp_path / "server" / "kb_embed.py")
    _touch(tmp_path / ".git" / "config")
    _touch(tmp_path / ".git" / "kb_embed.py")
    _touch(tmp_path / ".sync-master" / ".git", "gitdir: ../.git/worktrees/sync-master\n")
    _touch(tmp_path / ".sync-master" / "server" / "kb_embed.py")
    _touch(tmp_path / ".sync-master.pytest-isolated" / ".git", "gitdir: ../.git/worktrees/x\n")
    _touch(tmp_path / ".sync-master.pytest-isolated" / "kb_embed.py")

    found = main_worktree_files(tmp_path, "kb_embed.py")

    assert [p.relative_to(tmp_path).as_posix() for p in found] == ["server/kb_embed.py"]


def test_main_worktree_files_keeps_real_duplicates_sorted(tmp_path):
    _touch(tmp_path / "server" / "kb_embed.py")
    _touch(tmp_path / "docker" / "kb_embed.py")

    found = main_worktree_files(tmp_path, "kb_embed.py")

    assert [p.relative_to(tmp_path).as_posix() for p in found] == [
        "docker/kb_embed.py",
        "server/kb_embed.py",
    ]
