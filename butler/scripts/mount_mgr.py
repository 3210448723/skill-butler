#!/usr/bin/env python3
"""Skill Butler 跨 Agent 挂载管理器：支持全局共享常驻配置 + 单 Agent 按需 DIY 覆盖 + 宿主内置原生技能只读防遮蔽。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from core import (
    PROTECTED_AGENT_ENTRIES,
    ControlPlane,
    atomic_write_json,
    bundled_repo_root,
    create_dir_link,
    emit_output,
    is_dir_link,
    load_json,
    normalize_cli_global_flags,
    read_link_target,
    remove_dir_link,
    scan_host_builtin_skills,
    utc_now_iso,
)
from ledger_ops import load_registry, rebuild_derived_views

BUTLER_ENTRY_NAME = "skill-butler"


def default_host_agent_dirs(cp: ControlPlane | None = None) -> dict[str, Path]:
    cfg_targets = (cp.settings.get("agent_targets") if cp else None) or {
        "agents": "~/.agents/skills",
        "claude": "~/.claude/skills",
        "codex": "~/.codex/skills",
        "cursor": "~/.cursor/skills",
        "antigravity": "~/.gemini/antigravity/skills",
    }
    return {k: Path(v).expanduser().resolve() for k, v in cfg_targets.items()}


def load_agents_state(cp: ControlPlane) -> tuple[dict[str, Path], dict[str, dict[str, Any]], bool]:
    """读取受管 Agent 目录映射与各 Agent DIY 个性化配置（优先读取控制面 agents.json，其次读取配置文件）。"""
    if not cp.agents_config_path.exists():
        return default_host_agent_dirs(cp), {}, False

    raw = load_json(cp.agents_config_path, default={})
    if "targets" in raw and isinstance(raw["targets"], dict):
        targets = {k: Path(v).expanduser().resolve() for k, v in raw["targets"].items()}
        profiles = raw.get("profiles", {})
    else:
        targets = {k: Path(v).expanduser().resolve() for k, v in raw.items() if isinstance(v, str)}
        profiles = {}
    return targets, profiles, True


def save_agents_state(cp: ControlPlane, targets: dict[str, Path], profiles: dict[str, dict[str, Any]]) -> None:
    payload = {
        "targets": {k: str(v) for k, v in targets.items()},
        "profiles": profiles,
    }
    atomic_write_json(cp.agents_config_path, payload)


def select_agents(
    targets: dict[str, Path], is_custom: bool, csv_names: str | None, cp: ControlPlane | None = None
) -> dict[str, Path]:
    if not csv_names:
        if not is_custom:
            enabled = (cp.settings.get("default_enabled_agents") if cp else None) or ["agents", "claude", "codex"]
            return {k: targets[k] for k in enabled if k in targets}
        return targets
    selected: dict[str, Path] = {}
    for name in (x.strip() for x in csv_names.split(",") if x.strip()):
        if name not in targets:
            raise ValueError(f"未注册的 Agent 标识 '{name}'；当前支持: {', '.join(targets.keys())}")
        selected[name] = targets[name]
    return selected


def _resolve_mount_source_for_agent(
    cp: ControlPlane,
    reg: dict[str, Any],
    skill_id: str,
    entry: dict[str, Any],
    agent_name: str,
    profiles: dict[str, dict[str, Any]],
) -> Path:
    """解析某技能针对特定 Agent 的挂载源：默认取主 vault_path；若配置了套件宿主变体且存在对应目录则自动匹配。"""
    default_src = cp.resolve_path(entry["vault_path"])
    suite_id = entry.get("suite_id")
    if not suite_id or suite_id not in reg["suites"]:
        return default_src

    suite_meta = reg["suites"][suite_id]
    prof_variants = profiles.get(agent_name, {}).get("suite_variants", {})
    variant_logical = prof_variants.get(suite_id) or suite_meta.get("agent_variants", {}).get(agent_name)
    if not variant_logical:
        return default_src

    vroot = cp.resolve_path(variant_logical)
    cname = entry.get("canonical_name") or skill_id
    for cand in (vroot / cname, vroot / skill_id):
        if (cand / "SKILL.md").is_file():
            return cand
    return default_src


def _assert_not_host_builtin(
    agent_name: str, agent_dir: Path, skill_id: str, protected_entries: frozenset[str] = PROTECTED_AGENT_ENTRIES
) -> None:
    """宿主原生技能只读保护门禁：严禁挂载与该宿主内置原生技能同名的软链，防止遮蔽或干扰宿主调优行为。"""
    if skill_id in protected_entries:
        raise PermissionError(f"只读保护拦截：禁止触碰宿主系统保留项 '{skill_id}'。")
    builtins = scan_host_builtin_skills({agent_name: agent_dir}, protected_entries)
    if skill_id in builtins:
        raise PermissionError(
            f"宿主原生技能只读防遮蔽拦截：Agent '{agent_name}' 内置区已存在原生技能 '{skill_id}' ({builtins[skill_id]})，"
            "为防止破坏宿主原生调优适配，禁止在该宿主下挂载同名技能（请使用带前缀的命名空间 ID 或在 DIY 中排除该宿主）。"
        )


def cmd_register_agent(cp: ControlPlane, args: argparse.Namespace) -> None:
    """在控制面登记或覆盖受管 Agent 的 skills 目录路径（可选 --keep-defaults 在既有默认列表基础上追加）。"""
    targets, profiles, is_custom = load_agents_state(cp)
    if not is_custom and not getattr(args, "keep_defaults", False):
        targets = {}
    target_dir = Path(args.skills_dir).expanduser().resolve()
    targets[args.name] = target_dir
    save_agents_state(cp, targets, profiles)
    emit_output(
        {
            "status": "agent_registered",
            "agent": args.name,
            "skills_dir": str(target_dir),
            "all_registered_agents": sorted(targets.keys()),
        },
        args.json,
    )


def cmd_mount_butler(cp: ControlPlane, args: argparse.Namespace) -> None:
    """将唯一常驻管家 skill-butler 挂载至目标 Agent 扫描目录。"""
    butler_src = (
        Path(args.butler_src).expanduser().resolve()
        if args.butler_src
        else (cp.butler_dir if (cp.butler_dir / "SKILL.md").exists() else bundled_repo_root())
    )
    if not (butler_src / "SKILL.md").is_file():
        raise FileNotFoundError(f"未找到管家入口 SKILL.md: {butler_src}")

    targets_all, _, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, args.agents, cp)
    actions: list[dict[str, str]] = []

    for ag_name, ag_dir in targets.items():
        link_path = ag_dir / BUTLER_ENTRY_NAME
        if is_dir_link(link_path):
            curr = read_link_target(link_path)
            if curr == butler_src:
                actions.append({"agent": ag_name, "path": str(link_path), "action": "already_mounted"})
                continue
            if not args.dry_run:
                remove_dir_link(link_path)
                mode = create_dir_link(butler_src, link_path)
                actions.append({"agent": ag_name, "path": str(link_path), "action": f"relinked ({mode})"})
            else:
                actions.append({"agent": ag_name, "path": str(link_path), "action": "would_relink"})
        elif link_path.exists():
            raise FileExistsError(f"安全拦截：'{link_path}' 已存在非链接真实目录，拒绝覆盖！")
        else:
            if not args.dry_run:
                mode = create_dir_link(butler_src, link_path)
                actions.append({"agent": ag_name, "path": str(link_path), "action": f"mounted ({mode})"})
            else:
                actions.append({"agent": ag_name, "path": str(link_path), "action": "would_mount"})

    emit_output(
        {"status": "dry_run" if args.dry_run else "ok", "butler_source": str(butler_src), "results": actions},
        args.json,
    )


def cmd_pin(cp: ControlPlane, args: argparse.Namespace) -> None:
    """将技能加入全局共享常驻集（pinned 或 always_on），默认同步挂载至所有受管 Agent（尊重单 Agent DIY 排除项）。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")

    entry = reg["skills"][args.skill_id]
    if entry.get("status") == "archived":
        raise ValueError(f"技能 '{args.skill_id}' 已归档，无法挂载。")

    new_residency = "always_on" if args.always_on else "pinned"
    if new_residency == "always_on" and not (args.reason or entry.get("residency_reason", "")).strip():
        raise ValueError("设置 --always-on 横切常驻时，必须通过 --reason 提供常驻理由。")

    targets_all, profiles, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, args.agents, cp)
    mounted = set(entry.get("mounted_agents", []))
    actions: list[dict[str, str]] = []

    for ag_name, ag_dir in targets.items():
        if args.skill_id in profiles.get(ag_name, {}).get("exclude_mounts", []):
            actions.append({"agent": ag_name, "path": str(ag_dir / args.skill_id), "action": "skipped_by_agent_diy"})
            continue

        _assert_not_host_builtin(ag_name, ag_dir, args.skill_id, cp.protected_entries)
        src_dir = _resolve_mount_source_for_agent(cp, reg, args.skill_id, entry, ag_name, profiles)
        link_path = ag_dir / args.skill_id

        if is_dir_link(link_path) and read_link_target(link_path) == src_dir:
            mounted.add(ag_name)
            actions.append({"agent": ag_name, "path": str(link_path), "action": "already_mounted"})
            continue
        if link_path.exists() or is_dir_link(link_path):
            raise FileExistsError(f"挂载冲突：'{link_path}' 已存在其他实体或异源链接，拒绝静默覆盖。")

        if args.dry_run:
            actions.append({"agent": ag_name, "path": str(link_path), "action": f"would_mount ({new_residency})"})
        else:
            mode = create_dir_link(src_dir, link_path)
            mounted.add(ag_name)
            actions.append({"agent": ag_name, "path": str(link_path), "action": f"mounted ({mode})"})

    if not args.dry_run:
        entry["residency"] = new_residency
        if args.reason:
            entry["residency_reason"] = args.reason.strip()
        entry["mounted_agents"] = sorted(mounted)
        if entry.get("status") != "locally_modified":
            entry["status"] = "pinned"
        entry["last_updated_at"] = utc_now_iso()
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)

    emit_output(
        {
            "status": "dry_run" if args.dry_run else "pinned",
            "skill_id": args.skill_id,
            "residency": new_residency,
            "results": actions,
        },
        args.json,
    )


def cmd_unpin(cp: ControlPlane, args: argparse.Namespace) -> None:
    """从全局共享常驻集中卸载技能链接（若某 Agent 在 DIY extra_mounts 中单独保留，则尊重该 DIY 配置）。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    if args.skill_id in cp.protected_entries:
        raise PermissionError(f"只读保护拦截：禁止触碰宿主系统目录: {args.skill_id}")

    entry = reg["skills"][args.skill_id]
    targets_all, profiles, _ = load_agents_state(cp)
    target_names = (
        [x.strip() for x in args.agents.split(",") if x.strip()]
        if args.agents
        else list(entry.get("mounted_agents") or targets_all.keys())
    )

    mounted = set(entry.get("mounted_agents", []))
    actions: list[dict[str, str]] = []

    for ag_name in target_names:
        if ag_name not in targets_all:
            continue
        if not args.agents and args.skill_id in profiles.get(ag_name, {}).get("extra_mounts", []):
            actions.append({"agent": ag_name, "action": "kept_by_agent_diy"})
            continue

        link_path = targets_all[ag_name] / args.skill_id
        if not link_path.exists() and not is_dir_link(link_path):
            mounted.discard(ag_name)
            actions.append({"agent": ag_name, "path": str(link_path), "action": "not_present"})
            continue
        if not is_dir_link(link_path):
            raise PermissionError(f"安全拦截：'{link_path}' 是真实物理目录而非软链/联接，拒绝移除！")

        if args.dry_run:
            actions.append({"agent": ag_name, "path": str(link_path), "action": "would_unmount"})
        else:
            remove_dir_link(link_path)
            mounted.discard(ag_name)
            actions.append({"agent": ag_name, "path": str(link_path), "action": "unmounted"})

    if not args.dry_run:
        entry["mounted_agents"] = sorted(mounted)
        if not args.agents:
            entry["residency"] = "on_demand"
            if entry.get("status") == "pinned" and not mounted:
                entry["status"] = "vaulted"
        entry["last_updated_at"] = utc_now_iso()
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)

    emit_output({"status": "dry_run" if args.dry_run else "unpinned", "skill_id": args.skill_id, "results": actions}, args.json)


def _sync_agent_links(
    cp: ControlPlane,
    reg: dict[str, Any],
    targets: dict[str, Path],
    profiles: dict[str, dict[str, Any]],
    dry_run: bool,
) -> list[dict[str, str]]:
    """根据 '全局共享常驻集 + 单 Agent DIY 增减项' 确定性对齐各 Agent 目录的挂载状态。"""
    global_residents = {
        sid
        for sid, entry in reg["skills"].items()
        if entry.get("status") != "archived" and entry.get("residency") in ("always_on", "pinned")
    }
    managed_ids = set(reg["skills"].keys())
    actions: list[dict[str, str]] = []

    for ag_name, ag_dir in targets.items():
        prof = profiles.get(ag_name, {})
        extras = {s for s in prof.get("extra_mounts", []) if s in reg["skills"] and reg["skills"][s].get("status") != "archived"}
        excludes = set(prof.get("exclude_mounts", []))
        desired = (global_residents - excludes) | extras

        # 先挂载缺失或需切换宿主变体的期望项
        for sid in sorted(desired):
            _assert_not_host_builtin(ag_name, ag_dir, sid, cp.protected_entries)
            entry = reg["skills"][sid]
            src_dir = _resolve_mount_source_for_agent(cp, reg, sid, entry, ag_name, profiles)
            link_path = ag_dir / sid

            if is_dir_link(link_path):
                if read_link_target(link_path) == src_dir:
                    if not dry_run:
                        entry["mounted_agents"] = sorted(set(entry.get("mounted_agents", [])) | {ag_name})
                    continue
                if dry_run:
                    actions.append({"agent": ag_name, "skill_id": sid, "action": "would_relink_variant"})
                else:
                    remove_dir_link(link_path)
                    mode = create_dir_link(src_dir, link_path)
                    entry["mounted_agents"] = sorted(set(entry.get("mounted_agents", [])) | {ag_name})
                    actions.append({"agent": ag_name, "skill_id": sid, "action": f"relinked ({mode})"})
            elif link_path.exists():
                raise FileExistsError(f"同步冲突：'{link_path}' 已存在非链接真实物理目录！")
            else:
                if dry_run:
                    actions.append({"agent": ag_name, "skill_id": sid, "action": "would_mount"})
                else:
                    mode = create_dir_link(src_dir, link_path)
                    entry["mounted_agents"] = sorted(set(entry.get("mounted_agents", [])) | {ag_name})
                    actions.append({"agent": ag_name, "skill_id": sid, "action": f"mounted ({mode})"})

        # 再清理已不在期望集合中的受管技能软链（严格跳过宿主内置保护项与 skill-butler）
        if ag_dir.is_dir():
            for child in sorted(ag_dir.iterdir()):
                if child.name in cp.protected_entries or child.name == BUTLER_ENTRY_NAME:
                    continue
                if child.name in managed_ids and child.name not in desired and is_dir_link(child):
                    if dry_run:
                        actions.append({"agent": ag_name, "skill_id": child.name, "action": "would_unmount"})
                    else:
                        remove_dir_link(child, cp.protected_entries)
                        ent = reg["skills"][child.name]
                        ent["mounted_agents"] = sorted(set(ent.get("mounted_agents", [])) - {ag_name})
                        actions.append({"agent": ag_name, "skill_id": child.name, "action": "unmounted"})

    if not dry_run:
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)
    return actions


def cmd_diy(cp: ControlPlane, args: argparse.Namespace) -> None:
    """配置单个受管 Agent 的按需 DIY 挂载覆盖（在全局共享基线之上额外增加、排除或绑定套件变体）并自动同步。"""
    targets_all, profiles, is_custom = load_agents_state(cp)
    if args.agent not in targets_all:
        raise ValueError(f"未注册的 Agent '{args.agent}'；可选: {', '.join(targets_all.keys())}")

    reg = load_registry(cp)
    prof = profiles.setdefault(args.agent, {"extra_mounts": [], "exclude_mounts": [], "suite_variants": {}})
    prof.setdefault("extra_mounts", [])
    prof.setdefault("exclude_mounts", [])
    prof.setdefault("suite_variants", {})

    if args.reset:
        profiles.pop(args.agent, None)
    else:
        for sid in args.add or []:
            if sid not in reg["skills"]:
                raise KeyError(f"未知的 skill_id: {sid}")
            _assert_not_host_builtin(args.agent, targets_all[args.agent], sid, cp.protected_entries)
            if sid not in prof["extra_mounts"]:
                prof["extra_mounts"].append(sid)
            if sid in prof["exclude_mounts"]:
                prof["exclude_mounts"].remove(sid)

        for sid in args.exclude or []:
            if sid not in prof["exclude_mounts"]:
                prof["exclude_mounts"].append(sid)
            if sid in prof["extra_mounts"]:
                prof["extra_mounts"].remove(sid)

        for pair in args.suite_variant or []:
            if "=" not in pair:
                raise ValueError("--suite-variant 格式须为 '<suite_id>=<variant_path_or_logical>'")
            st_id, vpath = [x.strip() for x in pair.split("=", 1)]
            prof["suite_variants"][st_id] = vpath

    if not args.dry_run:
        save_agents_state(cp, targets_all, profiles)

    selected = select_agents(targets_all, is_custom, args.agent, cp)
    sync_actions = _sync_agent_links(cp, reg, selected, profiles, args.dry_run)
    emit_output(
        {
            "status": "dry_run" if args.dry_run else "diy_updated",
            "agent": args.agent,
            "profile": profiles.get(args.agent, {}),
            "sync_actions": sync_actions,
        },
        args.json,
    )


def cmd_sync_mounts(cp: ControlPlane, args: argparse.Namespace) -> None:
    """将全局共享常驻配置与各 Agent DIY 差异化配置一键对齐到各扫描目录。"""
    targets_all, profiles, is_custom = load_agents_state(cp)
    selected = select_agents(targets_all, is_custom, args.agents, cp)
    reg = load_registry(cp)
    actions = _sync_agent_links(cp, reg, selected, profiles, args.dry_run)
    emit_output({"status": "dry_run" if args.dry_run else "synced", "actions": actions}, args.json)


def cmd_mount_shared(cp: ControlPlane, args: argparse.Namespace) -> None:
    src = Path(args.source_dir).expanduser().resolve()
    parent = Path(args.target_parent_dir).expanduser().resolve()
    link_name = args.name or src.name
    link_path = parent / link_name

    if args.dry_run:
        emit_output({"status": "dry_run", "source": str(src), "link_path": str(link_path)}, args.json)
        return

    mode = create_dir_link(src, link_path)
    emit_output({"status": "shared_mounted", "mode": mode, "source": str(src), "link_path": str(link_path)}, args.json)


def cmd_status(cp: ControlPlane, args: argparse.Namespace) -> None:
    """巡检所有已登记 Agent 扫描目录：汇报挂载链接、DIY 配置、只读宿主原生技能与未纳管平铺警告。"""
    targets_all, profiles, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, args.agents, cp)
    report: dict[str, Any] = {}

    for ag_name, ag_dir in targets.items():
        builtins = scan_host_builtin_skills({ag_name: ag_dir}, cp.protected_entries)
        if not ag_dir.exists():
            report[ag_name] = {
                "path": str(ag_dir),
                "exists": False,
                "diy_profile": profiles.get(ag_name, {}),
                "readonly_host_builtins": sorted(builtins.keys()),
            }
            continue
        links: list[dict[str, Any]] = []
        protected: list[str] = []
        unmanaged_dirs: list[str] = []

        for child in sorted(ag_dir.iterdir(), key=lambda p: p.name.lower()):
            if child.name in cp.protected_entries:
                protected.append(child.name)
            elif is_dir_link(child):
                tgt = read_link_target(child)
                links.append({"name": child.name, "target": str(tgt), "healthy": tgt.is_dir()})
            elif child.is_dir():
                unmanaged_dirs.append(child.name)

        report[ag_name] = {
            "path": str(ag_dir),
            "exists": True,
            "mounted_links": links,
            "diy_profile": profiles.get(ag_name, {}),
            "protected_entries": protected,
            "protected_readonly_entries": protected,
            "readonly_host_builtins": sorted(builtins.keys()),
            "unmanaged_plain_dirs_count": len(unmanaged_dirs),
            "unmanaged_sample": unmanaged_dirs[:10],
        }

    emit_output({"agents": report}, args.json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Skill Butler 多 Agent 共享挂载与单宿主 DIY 管理器")
    parser.add_argument("--root", help="控制面根目录（默认读取 SKILL_BUTLER_HOME 或 ~/.skill-butler）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    sub = parser.add_subparsers(dest="command", required=True)

    p_reg = sub.add_parser("register-agent", help="登记或覆盖受管 Agent 的 skills 目录路径")
    p_reg.add_argument("name")
    p_reg.add_argument("skills_dir")
    p_reg.add_argument("--keep-defaults", action="store_true", help="首次自定义登记时保留默认 Agent 集合并在此基础上追加")

    p_mb = sub.add_parser("mount-butler", help="将 skill-butler 常驻入口挂载至 Agent 目录")
    p_mb.add_argument("--agents")
    p_mb.add_argument("--butler-src")
    p_mb.add_argument("--dry-run", action="store_true")

    p_pin = sub.add_parser("pin", help="加入全局共享常驻集（pinned 或 --always-on）并同步挂载")
    p_pin.add_argument("skill_id")
    p_pin.add_argument("--always-on", action="store_true")
    p_pin.add_argument("--reason", default="")
    p_pin.add_argument("--agents")
    p_pin.add_argument("--dry-run", action="store_true")

    p_unpin = sub.add_parser("unpin", help="从全局常驻集安全摘除挂载链接")
    p_unpin.add_argument("skill_id")
    p_unpin.add_argument("--agents")
    p_unpin.add_argument("--dry-run", action="store_true")

    p_diy = sub.add_parser("diy", help="针对特定 Agent 按需定制额外常驻、排除项或绑定套件变体")
    p_diy.add_argument("agent", help="目标 Agent 名称（如 codex, claude）")
    p_diy.add_argument("--add", action="append", help="仅在该 Agent 额外常驻的 skill_id")
    p_diy.add_argument("--exclude", action="append", help="仅在该 Agent 屏蔽的全局常驻 skill_id")
    p_diy.add_argument("--suite-variant", action="append", help="为该 Agent 绑定套件变体路径 '<suite_id>=<path>'")
    p_diy.add_argument("--reset", action="store_true", help="清空该 Agent 的 DIY 配置，恢复完全继承全局配置")
    p_diy.add_argument("--dry-run", action="store_true")

    p_sync = sub.add_parser("sync-mounts", help="按全局共享集与各 Agent DIY 配置执行幂等挂载对齐")
    p_sync.add_argument("--agents")
    p_sync.add_argument("--dry-run", action="store_true")

    p_sh = sub.add_parser("mount-shared", help="挂载跨技能共享资源目录联接（如 shared-references）")
    p_sh.add_argument("source_dir")
    p_sh.add_argument("target_parent_dir")
    p_sh.add_argument("--name", default="")
    p_sh.add_argument("--dry-run", action="store_true")

    p_st = sub.add_parser("status", help="查看各 Agent 目录挂载状态、只读宿主内置项与未纳管平铺警告")
    p_st.add_argument("--agents")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args(normalize_cli_global_flags(sys.argv[1:]))
    cp = ControlPlane(args.root)

    dispatch = {
        "register-agent": cmd_register_agent,
        "mount-butler": cmd_mount_butler,
        "pin": cmd_pin,
        "unpin": cmd_unpin,
        "diy": cmd_diy,
        "sync-mounts": cmd_sync_mounts,
        "mount-shared": cmd_mount_shared,
        "status": cmd_status,
    }
    try:
        dispatch[args.command](cp, args)
    except Exception as exc:
        if args.json:
            emit_output({"error": str(exc)}, True)
        else:
            print(f"[错误] {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
