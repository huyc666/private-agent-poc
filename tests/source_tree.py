"""主工作树源文件扫描助手。

仓库根下可能存在用于同步 ``master`` 的嵌套 git worktree（如 ``.sync-master``）；
它只是本机开发布局、不在提交内容内。需要断言「全仓库唯一源文件」的测试应只扫描
主工作树，跳过嵌套的 git 工作树 / 克隆 / 子模块（子目录自带 ``.git``）。
"""
from __future__ import annotations

import os
from pathlib import Path


def main_worktree_files(root: Path, name: str) -> list[Path]:
    """返回 ``root`` 主工作树内文件名等于 ``name`` 的文件，按相对路径排序。"""
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        dirnames[:] = sorted(
            d for d in dirnames
            if d != ".git" and not (base / d / ".git").exists()
        )
        if name in filenames:
            found.append(base / name)
    return sorted(found, key=lambda p: p.relative_to(root).as_posix())
