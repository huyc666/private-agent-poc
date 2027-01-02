"""公开接口兼容 facade 的共享实现（24.7）。

六个历史拆分包（agent / auth / packs / schedulers / orchestration / pack_draft）
的 ``__init__.py`` 只声明 ``EXPORTS``（owner 子模块 -> 名字元组），由
``install_facade`` 生成读委派 facade：

* 读取声明的名字时始终按 owner 子模块「活读」，monkeypatch owner 立即生效；
* 写入声明的名字会转发到 owner 子模块并发 ``DeprecationWarning``
  （写转发将在 v0.111 移除，请改为直接补丁 owner 子模块）；
* 写入未声明的名字只落在 facade 自身命名空间，不再猜测性地传播到子模块。
"""
from __future__ import annotations

import importlib
import sys
import types
import warnings
from collections.abc import Iterable, Mapping
from typing import Any

REMOVAL_VERSION = "v0.111"
WRITE_DEPRECATION = (
    "[24.7 弃用] 在 {package} 上写入 {name} 会转发到 {owner_module}；"
    "写转发已弃用，将在 " + REMOVAL_VERSION + " 移除，请改为直接补丁 {owner_module}.{name}"
)

__all__ = ["CompatFacadeModule", "REMOVAL_VERSION", "WRITE_DEPRECATION", "install_facade"]


class CompatFacadeModule(types.ModuleType):
    """兼容 facade 模块类型：读取活读 owner，声明名写入转发并告警。"""

    def __getattribute__(self, name: str) -> Any:
        owners = types.ModuleType.__getattribute__(self, "_OWNERS")
        owner = owners.get(name)
        if owner:
            package = types.ModuleType.__getattribute__(self, "__name__")
            return getattr(importlib.import_module(f"{package}.{owner}"), name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name: str, value: Any) -> None:
        owners = types.ModuleType.__getattribute__(self, "_OWNERS")
        owner = owners.get(name)
        if owner:
            package = types.ModuleType.__getattribute__(self, "__name__")
            owner_module = f"{package}.{owner}"
            setattr(importlib.import_module(owner_module), name, value)
            warnings.warn(
                WRITE_DEPRECATION.format(package=package, name=name, owner_module=owner_module),
                DeprecationWarning,
                stacklevel=2,
            )
        types.ModuleType.__setattr__(self, name, value)


def install_facade(module_name: str, exports: Mapping[str, Iterable[str]]) -> types.ModuleType:
    """按 ``exports``（owner -> 名字）把 ``sys.modules[module_name]`` 装配成 facade。"""
    module = sys.modules[module_name]
    owners: dict[str, str] = {}
    declared: dict[str, tuple[str, ...]] = {}
    resolved: dict[str, Any] = {}
    for owner, names in exports.items():
        owner_module = importlib.import_module(f"{module_name}.{owner}")
        names = tuple(names)
        for name in names:
            previous = owners.get(name)
            if previous is not None:
                raise ValueError(f"{module_name}: {name} 被 {previous} 与 {owner} 重复声明")
            try:
                resolved[name] = getattr(owner_module, name)
            except AttributeError:
                raise AttributeError(f"{module_name}.{owner} 缺少声明名 {name}") from None
            owners[name] = owner
        declared[owner] = names
    for name, value in resolved.items():
        types.ModuleType.__setattr__(module, name, value)
    types.ModuleType.__setattr__(module, "_OWNERS", owners)
    types.ModuleType.__setattr__(module, "_EXPORTS", declared)
    types.ModuleType.__setattr__(
        module, "__all__", sorted(name for name in owners if not name.startswith("_"))
    )
    types.ModuleType.__setattr__(module, "__class__", CompatFacadeModule)
    return module
