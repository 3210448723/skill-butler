#!/usr/bin/env python3
"""Skill Butler 统一命令行总入口：遵循开闭原则支持四大核心引擎域、一键健康自检（doctor）与外部插件动态扩展。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core import (  # noqa: E402
    ControlPlane,
    create_dir_link,
    emit_output,
    is_dir_link,
    normalize_cli_global_flags,
    remove_dir_link,
)

VERSION = "1.0.0"

CORE_DOMAIN_SCRIPTS: dict[str, Path] = {
    "ledger": SCRIPTS_DIR / "ledger_ops.py",
    "mount": SCRIPTS_DIR / "mount_mgr.py",
    "diff": SCRIPTS_DIR / "diff_engine.py",
    "migrate": SCRIPTS_DIR / "migrate_mgr.py",
}

SHORTCUTS: dict[str, tuple[str, str]] = {
    # ledger 域快捷指令
    "init": ("ledger", "init"),
    "inspect": ("ledger", "inspect-source"),
    "inspect-source": ("ledger", "inspect-source"),
    "add-category": ("ledger", "add-category"),
    "reclassify": ("ledger", "reclassify"),
    "reclassify-suite": ("ledger", "reclassify-suite"),
    "register-suite": ("ledger", "register-suite"),
    "import-suite": ("ledger", "import-suite"),
    "stage": ("ledger", "stage"),
    "commit": ("ledger", "commit"),
    "abort": ("ledger", "abort"),
    "rebuild": ("ledger", "rebuild"),
    "browse": ("ledger", "browse"),
    "search": ("ledger", "search"),
    "record-use": ("ledger", "record-use"),
    "check-drift": ("ledger", "check-drift"),
    "audit": ("ledger", "audit"),
    "archive": ("ledger", "archive"),
    "restore": ("ledger", "restore"),
    "purge": ("ledger", "purge"),
    # mount 域快捷指令
    "register-agent": ("mount", "register-agent"),
    "mount-butler": ("mount", "mount-butler"),
    "pin": ("mount", "pin"),
    "unpin": ("mount", "unpin"),
    "diy": ("mount", "diy"),
    "sync-mounts": ("mount", "sync-mounts"),
    "status": ("mount", "status"),
    # diff 域快捷指令
    "snapshot": ("diff", "snapshot"),
    "gen-patch": ("diff", "gen-patch"),
    "record-mod": ("diff", "record-mod"),
    "stage-update": ("diff", "stage-update"),
    "three-way": ("diff", "three-way"),
    "apply-update": ("diff", "apply-update"),
    # migrate 域快捷指令
    "discover": ("migrate", "discover"),
    "generate-plan": ("migrate", "generate-plan"),
    "update-plan": ("migrate", "update-plan"),
    "organize": ("migrate", "organize"),
    "reconcile-pointers": ("migrate", "reconcile-pointers"),
    "flatten": ("migrate", "flatten"),
    "rollback": ("migrate", "rollback"),
}


def discover_plugin_domains(cp: ControlPlane) -> dict[str, Path]:
    """动态发现内部扩展脚本（ext_<name>.py）与用户插件目录（plugins/<name>.py），无需改动主入口即可扩展新命令域。"""
    plugins: dict[str, Path] = {}
    for ext in sorted(SCRIPTS_DIR.glob("ext_*.py")):
        plugins[ext.stem.removeprefix("ext_")] = ext

    raw_pdir = cp.settings.get("plugins_dir")
    if raw_pdir:
        pdir = Path(raw_pdir).expanduser().resolve()
        if pdir.is_dir():
            for fp in sorted(pdir.glob("*.py")):
                if not fp.name.startswith("_") and fp.stem not in CORE_DOMAIN_SCRIPTS:
                    plugins[fp.stem] = fp
    return plugins


def run_doctor(cp: ControlPlane, as_json: bool) -> None:
    """一键环境与控制面健康诊断（Python 版本、跨平台软链/Junction 能力、台账完整性与插件状态）。"""
    import yaml

    link_mode = "unavailable"
    with tempfile.TemporaryDirectory(prefix="sb_doc_") as td:
        tbase = Path(td)
        src = tbase / "src"
        lnk = tbase / "lnk"
        src.mkdir()
        try:
            link_mode = create_dir_link(src, lnk)
            if is_dir_link(lnk):
                remove_dir_link(lnk)
        except Exception as exc:
            link_mode = f"error: {exc}"

    plugins = discover_plugin_domains(cp)
    report = {
        "version": VERSION,
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "pyyaml_version": getattr(yaml, "__version__", "unknown"),
        "dir_link_capability": link_mode,
        "control_plane_root": str(cp.root),
        "control_plane_initialized": cp.registry_path.is_file() and cp.taxonomy_path.is_file(),
        "butler_runtime_deployed": (cp.butler_dir / "SKILL.md").is_file(),
        "configured_agents": {k: str(v) for k, v in cp.default_agent_targets().items()},
        "loaded_plugins": sorted(plugins.keys()),
        "healthy": link_mode in ("symlink", "junction"),
    }
    emit_output(report, as_json)


def print_help(plugins: dict[str, Path]) -> None:
    ext_line = f"\n已加载扩展插件域:\n  {', '.join(sorted(plugins.keys()))}\n" if plugins else ""
    print(
        f"Skill Butler v{VERSION} — 本地 Agent Skill 治理控制面 CLI\n\n"
        "用法:\n"
        "  skill-butler [--root <dir>] [--json] <domain> <subcommand> [args...]\n"
        "  skill-butler [--root <dir>] [--json] <shortcut|doctor> [args...]\n\n"
        "核心引擎域 (<domain>):\n"
        "  ledger   台账读写、动态多级分类/裂变、套件主变体导入、四层渐进浏览/检索、归档销毁\n"
        "  mount    多 Agent 共享常驻挂载、单 Agent DIY 个性化配置、宿主原生技能只读保护\n"
        "  diff     基准快照、补丁生成、手工漂移追认、三方差异对比与四选一更新裁决\n"
        "  migrate  存量扁平技能盘点溯源、同源关联聚类、‘扁平化 <-> 组织化’双向无损转换与事务回滚\n"
        f"{ext_line}\n"
        "内置诊断与快捷直通命令:\n"
        f"  doctor, {', '.join(sorted(SHORTCUTS.keys()))}"
    )


def main() -> None:
    argv = normalize_cli_global_flags(sys.argv[1:])
    if argv and argv[0] in ("-v", "--version"):
        print(f"skill-butler {VERSION}")
        return

    global_flags: list[str] = []
    explicit_root: str | None = None
    as_json = False
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok == "--json":
            global_flags.append("--json")
            as_json = True
            idx += 1
        elif tok == "--root" and idx + 1 < len(argv):
            explicit_root = argv[idx + 1]
            global_flags.extend(["--root", explicit_root])
            idx += 2
        elif tok.startswith("--root="):
            explicit_root = tok.split("=", 1)[1]
            global_flags.append(tok)
            idx += 1
        else:
            break

    cp = ControlPlane(explicit_root)
    plugins = discover_plugin_domains(cp)
    all_domains = {**CORE_DOMAIN_SCRIPTS, **plugins}

    if idx >= len(argv) or argv[idx] in ("-h", "--help"):
        print_help(plugins)
        return

    head = argv[idx]
    rest = argv[idx + 1 :]

    if head == "doctor":
        run_doctor(cp, as_json)
        return

    if head in all_domains:
        script = all_domains[head]
        cmd = [sys.executable, str(script), *global_flags, *rest]
    elif head in SHORTCUTS:
        dom, subcmd = SHORTCUTS[head]
        script = all_domains[dom]
        cmd = [sys.executable, str(script), *global_flags, subcmd, *rest]
    else:
        print(f"[错误] 未知命令域或快捷指令: '{head}'。请使用 --help 查看用法。", file=sys.stderr)
        sys.exit(1)

    env = os.environ.copy()
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{SCRIPTS_DIR}{os.pathsep}{existing_pp}" if existing_pp else str(SCRIPTS_DIR)
    completed = subprocess.run(cmd, env=env)
    sys.exit(completed.returncode)


if __name__ == "__main__":
    main()
