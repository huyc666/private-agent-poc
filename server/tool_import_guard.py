"""自定义工具源码的 import 与危险调用静态校验（v0.48.0 P0，24.5 自 custom_tools 拆出）。"""
import ast
import logging

from server import config

logger = logging.getLogger("server.custom_tools")


# ---- 工具代码 import 管控（v0.48.0 P0）----
# strict=True 白名单：stdlib 中够写计算与解析、且无进程/网络/解释器级副作用的
# 子集。注意刻意**不含 os 全量能力**：os.system/os.remove 是完整逃逸面；生成的
# 阈值工具只需读取环境变量，故按属性白名单放行 os.environ / os.getenv（见
# _TOOL_OS_ALLOWED_ATTRS），其余 os.* 属性一律拒绝。
TOOL_ALLOWED_MODULES = {
    "ast", "base64", "binascii", "calendar", "collections", "csv", "dataclasses",
    "datetime", "decimal", "difflib", "enum", "fractions", "functools", "hashlib",
    "hmac", "io", "itertools", "json", "logging", "math", "operator", "os",
    "pathlib", "random", "re", "sqlite3", "statistics", "string", "sys",
    "textwrap", "time", "typing", "unicodedata", "urllib", "uuid",
    # v0.87：KB 包工具需要直读只读索引（sqlite3）、读 numpy 向量、
    # 在函数体内惰性导入 fastembed，并复用共享精排模块 kb_rerank。
    "numpy", "fastembed", "formula_eval", "kb_rerank", "__future__",
    # P18.4：KB 索引 PG 后端——包工具经共享模块 kb_index_pg 读 PG，
    # 驱动 psycopg 仅在其函数体内惰性导入（无驱动环境不会触发）。
    "psycopg", "kb_index_pg",
    # P19.5：本地嵌入模型加载保护（本地优先/超时/失败快返回）。
    "kb_embed",
    # P19.6：文档级可见范围规则（与包工具共用同一判定口径）。
    "kb_doc_acl",
}
# 两种模式都拒绝：直接命中即违规（提权/逃逸/进程操纵面）
TOOL_DENIED_MODULES = {
    "server", "tools", "sandbox", "subprocess", "ctypes", "socket",
    "multiprocessing", "importlib", "builtins", "shutil", "pty", "resource",
    "signal",
}
# strict 模式下 os 仅放行这些属性（读取环境变量拿阈值，不给文件/进程操作）
_TOOL_OS_ALLOWED_ATTRS = {"environ", "getenv"}
# 两种模式都禁止的调用名（动态执行/动态取属性绕静态检查）
_TOOL_DENIED_CALLS = {
    "__import__", "eval", "exec", "compile", "getattr",
    # v0.87：动态取命名空间可绕过 import 白名单（纵深防御）
    "vars", "globals", "locals",
}
# 受控模块：只允许按根模块导入，且禁止 asname 别名（避免别名绕过属性检查）
# 受控模块：只允许按根模块导入，且禁止 asname 别名（避免别名绕过属性检查）
_TOOL_CONTROLLED_MODULES = {"os", "sys", "fastembed", "formula_eval",
                            "kb_rerank", "kb_index_pg", "kb_embed",
                            "kb_doc_acl"}
# os 的 ImportFrom 只放行这两个名字（读取环境变量）
_TOOL_OS_ALLOWED_NAMES = {"environ", "getenv"}
# sys 只允许属性读取 stderr / stdout（sys.path 等一律拒绝）
_TOOL_SYS_ALLOWED_ATTRS = {"stderr", "stdout"}
# 两种模式都拒绝的反射链/内建命名空间入口（纵深防御，v0.87 CR-09）：
# __builtins__.eval / ['eval']、().__class__.__base__.__subclasses__()、__globals__ 等。
_TOOL_DENIED_ATTRS = {
    "__builtins__", "__class__", "__base__", "__bases__", "__subclasses__",
    "__mro__", "__globals__", "__code__", "__closure__", "__dict__",
    "__import__", "__loader__", "__spec__",
}


def _scope_of(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST:
    """返回最近的非模块级作用域（函数体 / 类体 / 模块）。"""
    cur = parents.get(node)
    while cur is not None:
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return cur
        cur = parents.get(cur)
    return ast.Module


def check_tool_imports(code: str, strict: bool = False) -> list[str]:
    """静态检查工具代码的 import 与危险调用。返回违规项列表（空 = 通过）。

    strict=False（存量包扫描期体检）：只查 TOOL_DENIED_MODULES 拒绝表与危险调用；
    strict=True（用户/文档生成的代码，write_custom_tool / write_pack_from_spec）：
    白名单制，未列入 TOOL_ALLOWED_MODULES（含 config.SANDBOX_TOOL_ALLOWED_MODULES
    追加项）的模块一律拒绝；os 按属性白名单收窄；sys 只放行 stderr/stdout；
    fastembed 只放行函数体内的 `from fastembed import TextEmbedding`；受控模块
    禁止 asname 别名与子模块导入；额外禁 sys.path 写入。
    语法错误返回单元素列表（与 validate_tool_code 的错误文案口径一致）。
    """
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return ["Python 语法错误，无法解析 import"]
    allowed = TOOL_ALLOWED_MODULES | config.SANDBOX_TOOL_ALLOWED_MODULES
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in _TOOL_DENIED_ATTRS:
            violations.append(f"第 {node.lineno} 行：禁止访问 {node.id}")
        elif isinstance(node, ast.Attribute) and node.attr in _TOOL_DENIED_ATTRS:
            violations.append(f"第 {node.lineno} 行：禁止访问 {node.attr}")
        elif isinstance(node, ast.Name) and node.id in _TOOL_DENIED_CALLS:
            # 直接调用已由下方 Call 分支报「禁止调用」；这里拦把它当值引用（f = vars）
            parent = parents.get(node)
            if not (isinstance(parent, ast.Call) and parent.func is node):
                violations.append(f"第 {node.lineno} 行：禁止引用 {node.id}")
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in TOOL_DENIED_MODULES:
                    violations.append(
                        f"第 {node.lineno} 行：导入了禁止模块 {root}")
                    continue
                if not strict:
                    continue
                if root not in allowed:
                    violations.append(
                        f"第 {node.lineno} 行：模块 {root} 不在允许清单内")
                    continue
                if root == "fastembed":
                    # fastembed 只允许函数体内 `from fastembed import TextEmbedding`
                    violations.append(
                        f"第 {node.lineno} 行：fastembed 只允许在函数体内 "
                        f"`from fastembed import TextEmbedding`")
                elif root in _TOOL_CONTROLLED_MODULES:
                    if alias.asname:
                        violations.append(
                            f"第 {node.lineno} 行：模块 {root} 禁止使用别名导入")
                    elif alias.name != root:
                        violations.append(
                            f"第 {node.lineno} 行：模块 {root} 只允许按根模块导入")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                violations.append(
                    f"第 {node.lineno} 行：禁止相对导入")
                continue
            root = (node.module or "").split(".")[0]
            if root in TOOL_DENIED_MODULES:
                violations.append(
                    f"第 {node.lineno} 行：导入了禁止模块 {root}")
                continue
            if not strict:
                continue
            if root not in allowed:
                violations.append(
                    f"第 {node.lineno} 行：模块 {root} 不在允许清单内")
                continue
            names = [a.name for a in node.names]
            if any(n == "*" for n in names):
                violations.append(
                    f"第 {node.lineno} 行：禁止星号导入")
                continue
            if any(a.asname for a in node.names):
                violations.append(
                    f"第 {node.lineno} 行：禁止使用别名导入")
                continue
            if root == "sys":
                violations.append(
                    f"第 {node.lineno} 行：sys 只允许 `import sys`（仅读 stderr/stdout）")
            elif root == "os":
                extra = [n for n in names if n not in _TOOL_OS_ALLOWED_NAMES]
                if extra:
                    violations.append(
                        f"第 {node.lineno} 行：from os 仅放行 "
                        f"{sorted(_TOOL_OS_ALLOWED_NAMES)}")
            elif root == "fastembed":
                if node.module != "fastembed" or names != ["TextEmbedding"]:
                    violations.append(
                        f"第 {node.lineno} 行：fastembed 仅放行 "
                        f"`from fastembed import TextEmbedding`")
                scope = _scope_of(node, parents)
                if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    violations.append(
                        f"第 {node.lineno} 行：fastembed 只能在函数体内导入")
            elif root in ("formula_eval", "kb_rerank", "kb_embed", "kb_doc_acl"):
                # spec P4 ⑤：允许 `import X` 与 `from X import ...`，
                # 但 module 必须精确等于根名（禁 X.sub），asname/星号已在上面拒绝。
                if node.module != root:
                    violations.append(
                        f"第 {node.lineno} 行：模块 {root} 只允许按根模块导入")
            elif root in _TOOL_CONTROLLED_MODULES:
                violations.append(
                    f"第 {node.lineno} 行：模块 {root} 只允许按根模块导入")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Name) and fn.id in _TOOL_DENIED_CALLS:
                violations.append(
                    f"第 {node.lineno} 行：禁止调用 {fn.id}()")
            elif (isinstance(fn, ast.Attribute)
                    and isinstance(fn.value, ast.Name)
                    and fn.value.id == "importlib"
                    and fn.attr == "import_module"):
                violations.append(
                    f"第 {node.lineno} 行：禁止调用 importlib.import_module()")
        elif strict and isinstance(node, ast.Attribute):
            # os 属性收窄：只放行 environ / getenv 两个环境变量读取入口
            if (isinstance(node.value, ast.Name) and node.value.id == "os"
                    and node.attr not in _TOOL_OS_ALLOWED_ATTRS):
                violations.append(
                    f"第 {node.lineno} 行：os.{node.attr} 不在允许范围"
                    f"（仅放行 {sorted(_TOOL_OS_ALLOWED_ATTRS)}）")
            # sys 属性收窄：只放行 stderr / stdout（写日志），sys.path 一律拒绝
            if (isinstance(node.value, ast.Name) and node.value.id == "sys"
                    and node.attr not in _TOOL_SYS_ALLOWED_ATTRS):
                violations.append(f"第 {node.lineno} 行：禁止操作 sys.{node.attr}")
    return violations
