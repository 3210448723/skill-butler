#!/usr/bin/env python3
"""Skill Butler 魔改留痕与三方冲突裁决引擎：基准快照、Unified Diff 补丁、漂移追认、三方对比与四选一更新落盘。"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from core import (
    HASH_IGNORED_NAMES,
    HASH_IGNORED_SUFFIXES,
    ControlPlane,
    atomic_write_json,
    atomic_write_text,
    atomic_write_yaml,
    compute_tree_hash,
    emit_output,
    load_yaml,
    normalize_cli_global_flags,
    utc_now_iso,
)
from ledger_ops import copy_clean_skill_tree, load_registry, rebuild_derived_views


def collect_rel_files(root: Path) -> dict[str, Path]:
    """收集目录下所有有效文件的相对 POSIX 路径映射（忽略 .git 与缓存文件）。"""
    result: dict[str, Path] = {}
    if not root.is_dir():
        return result
    for cur, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in HASH_IGNORED_NAMES)
        cur_p = Path(cur)
        for fname in sorted(filenames):
            if fname in HASH_IGNORED_NAMES or fname.endswith(HASH_IGNORED_SUFFIXES):
                continue
            fp = cur_p / fname
            if fp.is_file() and not fp.is_symlink():
                result[fp.relative_to(root).as_posix()] = fp
    return result


def read_normalized_file(path: Path) -> tuple[bool, list[str], str]:
    """读取文件并返回 (是否UTF8文本, 归一化文本行列表, 内容SHA256摘要)。"""
    raw = path.read_bytes()
    if b"\x00" not in raw:
        try:
            text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
            return True, text.splitlines(keepends=True), digest
        except UnicodeDecodeError:
            pass
    return False, [], hashlib.sha256(raw).hexdigest()


def generate_unified_tree_diff(
    old_dir: Path,
    new_dir: Path,
    old_prefix: str = "a",
    new_prefix: str = "b",
) -> tuple[str, list[str]]:
    """对比两个目录树，生成标准 Unified Diff 补丁文本与受影响文件相对路径清单。"""
    old_files = collect_rel_files(old_dir)
    new_files = collect_rel_files(new_dir)
    all_rels = sorted(set(old_files.keys()) | set(new_files.keys()))

    chunks: list[str] = []
    affected: list[str] = []

    for rel in all_rels:
        in_old = rel in old_files
        in_new = rel in new_files

        if in_old and in_new:
            t1, lines1, h1 = read_normalized_file(old_files[rel])
            t2, lines2, h2 = read_normalized_file(new_files[rel])
            if h1 == h2:
                continue
            affected.append(rel)
            if t1 and t2:
                diff = list(
                    difflib.unified_diff(
                        lines1,
                        lines2,
                        fromfile=f"{old_prefix}/{rel}",
                        tofile=f"{new_prefix}/{rel}",
                    )
                )
                chunks.append("".join(diff))
            else:
                chunks.append(f"Binary files {old_prefix}/{rel} and {new_prefix}/{rel} differ\n")
        elif in_old and not in_new:
            affected.append(rel)
            t1, lines1, _ = read_normalized_file(old_files[rel])
            if t1:
                diff = list(difflib.unified_diff(lines1, [], fromfile=f"{old_prefix}/{rel}", tofile="/dev/null"))
                chunks.append("".join(diff))
            else:
                chunks.append(f"Binary file {old_prefix}/{rel} deleted\n")
        else:
            affected.append(rel)
            t2, lines2, _ = read_normalized_file(new_files[rel])
            if t2:
                diff = list(difflib.unified_diff([], lines2, fromfile="/dev/null", tofile=f"{new_prefix}/{rel}"))
                chunks.append("".join(diff))
            else:
                chunks.append(f"Binary file {new_prefix}/{rel} added\n")

    return "\n".join(c.rstrip("\n") for c in chunks if c).strip() + ("\n" if affected else ""), affected


def _patch_paths(cp: ControlPlane, skill_id: str) -> tuple[Path, Path, Path]:
    p_root = cp.patches_dir / skill_id
    return p_root, p_root / "base.snapshot", p_root / "local.patch"


def _staged_update_dir(cp: ControlPlane, skill_id: str, custom_path: str | None = None) -> Path:
    if custom_path:
        return Path(custom_path).expanduser().resolve()
    return cp.staging_dir / f"{skill_id}--upstream"


def cmd_snapshot(cp: ControlPlane, args: argparse.Namespace) -> None:
    """首次修改受管技能前建立干净的 base.snapshot 基准快照；默认幂等保护已有原始基准不被二次魔改覆盖。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    vault_dir = cp.resolve_path(entry["vault_path"])
    _, snap_dir, _ = _patch_paths(cp, args.skill_id)

    if snap_dir.is_dir() and not args.force_refresh:
        emit_output(
            {
                "status": "snapshot_already_exists",
                "skill_id": args.skill_id,
                "base_snapshot": cp.to_logical_path(snap_dir),
                "note": "已保留首次修改前的原始上游基准快照，无需覆盖。",
            },
            args.json,
        )
        return

    live_hash = compute_tree_hash(vault_dir)
    if live_hash != entry.get("local_hash") and not args.allow_drifted_base:
        raise ValueError(
            f"快照安全拦截：技能 '{args.skill_id}' 磁盘文件已发生未登记的手工改动（live_hash != local_hash）！"
            "请使用 record-mod --baseline-dir <干净源> 追认留痕，或显式加 --allow-drifted-base 将当前状态作为快照。"
        )

    copy_clean_skill_tree(vault_dir, snap_dir)
    emit_output(
        {
            "status": "snapshot_created",
            "skill_id": args.skill_id,
            "base_snapshot": cp.to_logical_path(snap_dir),
            "snapshot_hash": compute_tree_hash(snap_dir),
        },
        args.json,
    )


def cmd_gen_patch(cp: ControlPlane, args: argparse.Namespace) -> None:
    """对比 base.snapshot 与当前 vault 目录，生成标准 Unified Diff 补丁文件 local.patch。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    vault_dir = cp.resolve_path(entry["vault_path"])
    _, snap_dir, patch_file = _patch_paths(cp, args.skill_id)

    if not snap_dir.is_dir():
        raise FileNotFoundError(f"未找到 '{args.skill_id}' 的基准快照 base.snapshot，请先执行 snapshot。")

    patch_text, affected = generate_unified_tree_diff(snap_dir, vault_dir, "base", "local")
    atomic_write_text(patch_file, patch_text)
    emit_output(
        {
            "status": "patch_generated",
            "skill_id": args.skill_id,
            "affected_files": affected,
            "patch_file": cp.to_logical_path(patch_file),
            "has_changes": len(affected) > 0,
        },
        args.json,
    )


def cmd_record_mod(cp: ControlPlane, args: argparse.Namespace) -> None:
    """确定性登记本地魔改或追认手工漂移：写入 local.patch、更新 modifications.yaml 与台账状态。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    reason = args.reason.strip()
    if not reason:
        raise ValueError("必须提供清晰的修改原因（--reason），供后续上游更新时做三方智能合并参考。")

    entry = reg["skills"][args.skill_id]
    vault_dir = cp.resolve_path(entry["vault_path"])
    _, snap_dir, patch_file = _patch_paths(cp, args.skill_id)
    baseline_note = "clean_upstream_snapshot"

    if not snap_dir.is_dir():
        if args.baseline_dir:
            bsrc = Path(args.baseline_dir).expanduser().resolve()
            copy_clean_skill_tree(bsrc, snap_dir)
            baseline_note = "seeded_from_baseline_dir"
        else:
            # 用户绕过管家直接改了文件且无原始备份时，以当前版本固化检查点并标记 locally_modified 阻断未来静默覆盖
            copy_clean_skill_tree(vault_dir, snap_dir)
            baseline_note = "checkpoint_at_manual_drift_reconciliation"

    patch_text, affected = generate_unified_tree_diff(snap_dir, vault_dir, "base", "local")
    atomic_write_text(patch_file, patch_text)

    live_hash = compute_tree_hash(vault_dir)
    if not affected and baseline_note == "clean_upstream_snapshot" and live_hash == entry.get("upstream_hash"):
        raise ValueError(f"技能 '{args.skill_id}' 与基准快照相比没有任何文件变更，无需登记魔改。")

    mods = load_yaml(cp.modifications_path, default={})
    now = utc_now_iso()
    mods[args.skill_id] = {
        "modified_at": now,
        "modified_by": args.by,
        "reason": reason,
        "affected_files": affected,
        "patch_file": cp.to_logical_path(patch_file),
        "base_snapshot": cp.to_logical_path(snap_dir),
        "baseline_type": baseline_note,
        "merge_preference": args.pref,
    }
    atomic_write_yaml(cp.modifications_path, mods)

    entry["status"] = "locally_modified"
    entry["local_hash"] = live_hash
    entry["last_updated_at"] = now
    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)

    emit_output(
        {
            "status": "modification_recorded",
            "skill_id": args.skill_id,
            "modified_by": args.by,
            "affected_files": affected,
            "baseline_type": baseline_note,
            "local_hash": live_hash,
        },
        args.json,
    )


def analyze_three_way(cp: ControlPlane, skill_id: str, staged_new: Path) -> dict[str, Any]:
    """基于 base.snapshot（旧上游）、vault（本地魔改）与 staged_new（新上游）执行三方变更分类与冲突提取。"""
    reg = load_registry(cp)
    entry = reg["skills"][skill_id]
    vault_dir = cp.resolve_path(entry["vault_path"])
    _, snap_dir, _ = _patch_paths(cp, skill_id)
    mods = load_yaml(cp.modifications_path, default={})
    mod_record = mods.get(skill_id, {})

    base_dir = snap_dir if snap_dir.is_dir() else vault_dir
    base_files = collect_rel_files(base_dir)
    local_files = collect_rel_files(vault_dir)
    up_files = collect_rel_files(staged_new)

    all_rels = sorted(set(base_files) | set(local_files) | set(up_files))
    upstream_only: list[str] = []
    local_only: list[str] = []
    identical_both: list[str] = []
    overlapping_conflicts: list[dict[str, str]] = []

    def _digest(fmap: dict[str, Path], key: str) -> str | None:
        return read_normalized_file(fmap[key])[2] if key in fmap else None

    for rel in all_rels:
        hb = _digest(base_files, rel)
        hl = _digest(local_files, rel)
        hu = _digest(up_files, rel)

        local_changed = hl != hb
        up_changed = hu != hb

        if not local_changed and not up_changed:
            continue
        if up_changed and not local_changed:
            upstream_only.append(rel)
        elif local_changed and not up_changed:
            local_only.append(rel)
        elif hl == hu:
            identical_both.append(rel)
        else:
            # 双方对同一文件做了不同修改（或一方修改、一方删除） -> 真实三方冲突
            b_lines = read_normalized_file(base_files[rel])[1] if rel in base_files else []
            l_lines = read_normalized_file(local_files[rel])[1] if rel in local_files else []
            u_lines = read_normalized_file(up_files[rel])[1] if rel in up_files else []
            diff_bl = "".join(difflib.unified_diff(b_lines, l_lines, fromfile=f"base/{rel}", tofile=f"local/{rel}"))
            diff_bu = "".join(difflib.unified_diff(b_lines, u_lines, fromfile=f"base/{rel}", tofile=f"upstream/{rel}"))
            c_type = "modify_delete" if (rel not in local_files or rel not in up_files) else "content_overlap"
            overlapping_conflicts.append(
                {
                    "file": rel,
                    "conflict_type": c_type,
                    "base_to_local_diff": diff_bl[:3000],
                    "base_to_upstream_diff": diff_bu[:3000],
                }
            )

    return {
        "skill_id": skill_id,
        "local_modification_reason": mod_record.get("reason", "(未记录原因)"),
        "merge_preference": mod_record.get("merge_preference", "ask_user"),
        "has_clean_base_snapshot": snap_dir.is_dir() and mod_record.get("baseline_type") != "checkpoint_at_manual_drift_reconciliation",
        "upstream_only_changed": upstream_only,
        "local_only_changed": local_only,
        "both_changed_identically": identical_both,
        "overlapping_conflicts": overlapping_conflicts,
        "decision_options": [
            "1. merged（推荐：AI 辅助三方合并，保留本地定制意图并合入上游新版，预览确认后刷新快照与补丁）",
            "2. accept_upstream（放弃本地魔改，直接采用上游新版覆盖并清理补丁，需二次确认）",
            "3. keep_local（跳过本次上游更新，保留当前本地版本不变）",
            "4. fork（转为 local_fork 独立自研，保留原技能 origin_skill_id 血缘并永久断开上游更新）",
        ],
    }


def cmd_stage_update(cp: ControlPlane, args: argparse.Namespace) -> None:
    """将上游新版本拉入暂存区执行更新预检：拦截未登记手工漂移，分流无感快进更新与魔改三方裁决。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    if entry.get("status") == "archived":
        raise ValueError(f"技能 '{args.skill_id}' 已归档，请先 restore 后再检查更新。")
    if entry.get("source_type") == "local_fork" and not args.force:
        emit_output(
            {
                "status": "skipped_local_fork",
                "skill_id": args.skill_id,
                "origin_skill_id": entry.get("origin_skill_id"),
                "note": "该技能已转为独立自研（local_fork），默认跳过上游更新检查。",
            },
            args.json,
        )
        return

    vault_dir = cp.resolve_path(entry["vault_path"])
    live_hash = compute_tree_hash(vault_dir)
    if live_hash != entry.get("local_hash"):
        emit_output(
            {
                "status": "blocked_unreconciled_drift",
                "skill_id": args.skill_id,
                "recorded_hash": entry.get("local_hash"),
                "live_hash": live_hash,
                "action_required": "检测到用户绕过管家手工修改了文件！请先调用 diff_engine.py record-mod --by manual_drift_reconciled --reason '...' 补录留痕，严禁直接覆盖。",
            },
            args.json,
        )
        sys.exit(2)

    new_src = Path(args.new_source_path).expanduser().resolve()
    if not (new_src / "SKILL.md").is_file():
        raise ValueError(f"上游新版目录无效（缺少 SKILL.md）: {new_src}")

    staged_new = _staged_update_dir(cp, args.skill_id)
    copy_clean_skill_tree(new_src, staged_new)
    new_up_hash = compute_tree_hash(staged_new)

    if new_up_hash == entry.get("upstream_hash"):
        shutil.rmtree(staged_new)
        emit_output({"status": "up_to_date", "skill_id": args.skill_id, "upstream_hash": new_up_hash}, args.json)
        return

    mods = load_yaml(cp.modifications_path, default={})
    is_modified = entry.get("status") == "locally_modified" or args.skill_id in mods

    if not is_modified:
        emit_output(
            {
                "status": "fast_forward_ready",
                "skill_id": args.skill_id,
                "old_upstream_hash": entry.get("upstream_hash"),
                "new_upstream_hash": new_up_hash,
                "staged_new_path": str(staged_new),
            },
            args.json,
        )
        return

    report = analyze_three_way(cp, args.skill_id, staged_new)
    emit_output(
        {
            "status": "conflict_requires_decision",
            "old_upstream_hash": entry.get("upstream_hash"),
            "new_upstream_hash": new_up_hash,
            "staged_new_path": str(staged_new),
            "three_way_report": report,
        },
        args.json,
    )


def cmd_three_way(cp: ControlPlane, args: argparse.Namespace) -> None:
    """输出结构化三方差异报告，并可选生成自动合并非重叠改动的合并草稿目录（--prepare-draft）。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    staged_new = _staged_update_dir(cp, args.skill_id, args.staged_new)
    if not staged_new.is_dir():
        raise FileNotFoundError(f"未找到暂存的上游新版目录: {staged_new}（请先执行 stage-update）")

    report = analyze_three_way(cp, args.skill_id, staged_new)

    if args.prepare_draft:
        draft_dir = Path(args.prepare_draft).expanduser().resolve()
        copy_clean_skill_tree(staged_new, draft_dir)
        vault_dir = cp.resolve_path(reg["skills"][args.skill_id]["vault_path"])
        # 将仅本地修改（上游未动）的文件确定性自动移植至合并草稿，仅留 overlapping_conflicts 供 AI/人工精细裁决
        for rel in report["local_only_changed"]:
            local_fp = vault_dir / rel
            draft_fp = draft_dir / rel
            if local_fp.is_file():
                draft_fp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(local_fp, draft_fp)
            elif draft_fp.exists():
                draft_fp.unlink()
        report["prepared_draft_dir"] = str(draft_dir)

    emit_output(report, args.json)


def cmd_apply_update(cp: ControlPlane, args: argparse.Namespace) -> None:
    """执行上游更新裁决落盘：严格阻断对魔改项的静默 fast_forward，对破坏性覆盖强制执行 --dry-run 与 --confirm 门禁。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    vault_dir = cp.resolve_path(entry["vault_path"])
    mods = load_yaml(cp.modifications_path, default={})

    live_hash = compute_tree_hash(vault_dir)
    if live_hash != entry.get("local_hash"):
        raise PermissionError(
            f"零静默覆盖门禁拦截：'{args.skill_id}' 存在未登记的手工磁盘漂移，严禁直接应用更新！请先执行 record-mod 追认。"
        )

    is_modified = entry.get("status") == "locally_modified" or args.skill_id in mods
    strategy = args.strategy
    staged_new = _staged_update_dir(cp, args.skill_id, args.staged_new)
    patch_root, snap_dir, patch_file = _patch_paths(cp, args.skill_id)
    now = utc_now_iso()

    if strategy == "fast_forward":
        if is_modified:
            raise PermissionError(
                f"零静默覆盖门禁拦截：技能 '{args.skill_id}' 处于 locally_modified 状态，严禁走 fast_forward 自动覆盖！"
                "请使用 three-way 审视冲突并选择 merged / accept_upstream / keep_local / fork。"
            )
        if not staged_new.is_dir():
            raise FileNotFoundError(f"未找到待更新暂存目录: {staged_new}")
        preview_diff, affected = generate_unified_tree_diff(vault_dir, staged_new, "current", "upstream_new")
        if args.dry_run:
            emit_output({"status": "dry_run", "strategy": strategy, "affected_files": affected, "diff_preview": preview_diff[:3000]}, args.json)
            return

        new_hash = compute_tree_hash(staged_new)
        copy_clean_skill_tree(staged_new, vault_dir)
        shutil.rmtree(staged_new)
        entry["upstream_hash"] = new_hash
        entry["local_hash"] = new_hash
        entry["last_updated_at"] = now
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)
        emit_output({"status": "updated_fast_forward", "skill_id": args.skill_id, "affected_files": affected, "new_hash": new_hash}, args.json)
        return

    if strategy == "keep_local":
        skipped_hash = compute_tree_hash(staged_new) if staged_new.is_dir() else None
        if not args.dry_run and staged_new.is_dir():
            shutil.rmtree(staged_new)
            entry["deferred_upstream_hash"] = skipped_hash
            entry["last_updated_at"] = now
            atomic_write_json(cp.registry_path, reg)
        emit_output(
            {"status": "dry_run" if args.dry_run else "kept_local", "skill_id": args.skill_id, "deferred_upstream_hash": skipped_hash},
            args.json,
        )
        return

    if strategy == "fork":
        origin = entry.get("origin_skill_id") or entry.get("source_ref") or args.skill_id
        if args.dry_run:
            emit_output(
                {
                    "status": "dry_run",
                    "strategy": "fork",
                    "skill_id": args.skill_id,
                    "will_set_source_type": "local_fork",
                    "origin_skill_id": origin,
                    "patches_to_archive_clean": str(patch_root) if patch_root.exists() else None,
                },
                args.json,
            )
            return

        if staged_new.is_dir():
            shutil.rmtree(staged_new)
        if patch_root.exists():
            shutil.rmtree(patch_root)
        if args.skill_id in mods:
            mods.pop(args.skill_id, None)
            atomic_write_yaml(cp.modifications_path, mods)

        entry["source_type"] = "local_fork"
        entry["origin_skill_id"] = origin
        entry["status"] = "pinned" if entry.get("residency") in ("pinned", "always_on") else "vaulted"
        entry["upstream_hash"] = live_hash
        entry["last_updated_at"] = now
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)
        emit_output({"status": "forked_to_local", "skill_id": args.skill_id, "origin_skill_id": origin}, args.json)
        return

    if strategy == "accept_upstream":
        if not staged_new.is_dir():
            raise FileNotFoundError(f"未找到暂存上游新版目录: {staged_new}")
        preview_diff, affected = generate_unified_tree_diff(vault_dir, staged_new, "local_modified", "upstream_new")
        impact = {
            "skill_id": args.skill_id,
            "strategy": "accept_upstream",
            "affected_vault_path": str(vault_dir),
            "will_discard_patch_dir": str(patch_root) if patch_root.exists() else None,
            "discarded_modification_reason": mods.get(args.skill_id, {}).get("reason"),
            "affected_files": affected,
            "diff_preview": preview_diff[:3000],
        }
        if args.dry_run or not args.confirm:
            emit_output(
                {
                    "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                    "warning": "高危覆盖门禁：accept_upstream 将彻底丢弃您的本地魔改与补丁！核对无误后请附加 --confirm 执行。",
                    **impact,
                },
                args.json,
            )
            if not args.dry_run and not args.confirm:
                sys.exit(2)
            return

        new_up_hash = compute_tree_hash(staged_new)
        copy_clean_skill_tree(staged_new, vault_dir)
        shutil.rmtree(staged_new)
        if patch_root.exists():
            shutil.rmtree(patch_root)
        if args.skill_id in mods:
            mods.pop(args.skill_id, None)
            atomic_write_yaml(cp.modifications_path, mods)

        entry["status"] = "pinned" if entry.get("residency") in ("pinned", "always_on") else "vaulted"
        entry["upstream_hash"] = new_up_hash
        entry["local_hash"] = new_up_hash
        entry["last_updated_at"] = now
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)
        emit_output({"status": "accepted_upstream", "skill_id": args.skill_id, "new_hash": new_up_hash}, args.json)
        return

    if strategy == "merged":
        if not args.merged_dir:
            raise ValueError("使用 --strategy merged 时，必须通过 --merged-dir 指定已完成三方合并的结果目录。")
        if not staged_new.is_dir():
            raise FileNotFoundError(f"未找到上游新版暂存目录（用于刷新基准快照）: {staged_new}")
        merged_src = Path(args.merged_dir).expanduser().resolve()
        if not (merged_src / "SKILL.md").is_file():
            raise ValueError(f"合并结果目录缺少合法的 SKILL.md: {merged_src}")

        preview_diff, changed_from_current = generate_unified_tree_diff(vault_dir, merged_src, "current_local", "merged_result")
        new_patch_text, custom_files_vs_new_up = generate_unified_tree_diff(staged_new, merged_src, "new_upstream", "merged_local")

        if args.dry_run or not args.confirm:
            emit_output(
                {
                    "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                    "warning": "请审阅三方合并后的最终差异预览，确认无误后附加 --confirm 落盘并刷新基准快照。",
                    "skill_id": args.skill_id,
                    "changed_files_from_current": changed_from_current,
                    "remaining_customized_files_vs_upstream": custom_files_vs_new_up,
                    "diff_preview": preview_diff[:4000],
                },
                args.json,
            )
            if not args.dry_run and not args.confirm:
                sys.exit(2)
            return

        new_up_hash = compute_tree_hash(staged_new)
        copy_clean_skill_tree(merged_src, vault_dir)
        copy_clean_skill_tree(staged_new, snap_dir)
        atomic_write_text(patch_file, new_patch_text)
        shutil.rmtree(staged_new)

        new_local_hash = compute_tree_hash(vault_dir)
        prev_mod = mods.get(args.skill_id, {})
        mods[args.skill_id] = {
            "modified_at": now,
            "modified_by": "user_via_agent",
            "reason": (args.reason or prev_mod.get("reason") or "三方合并保留本地定制").strip(),
            "affected_files": custom_files_vs_new_up,
            "patch_file": cp.to_logical_path(patch_file),
            "base_snapshot": cp.to_logical_path(snap_dir),
            "baseline_type": "clean_upstream_snapshot",
            "merge_preference": prev_mod.get("merge_preference", "ask_user"),
        }
        atomic_write_yaml(cp.modifications_path, mods)

        entry["status"] = "locally_modified"
        entry["upstream_hash"] = new_up_hash
        entry["local_hash"] = new_local_hash
        entry["last_updated_at"] = now
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)
        emit_output(
            {
                "status": "merged_and_refreshed",
                "skill_id": args.skill_id,
                "upstream_hash": new_up_hash,
                "local_hash": new_local_hash,
                "customized_files": custom_files_vs_new_up,
            },
            args.json,
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Skill Butler 魔改快照、补丁留痕与三方冲突裁决引擎")
    parser.add_argument("--root", help="控制面根目录（默认读取 SKILL_BUTLER_HOME 或 ~/.skill-butler）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出")
    sub = parser.add_subparsers(dest="command", required=True)

    p_snap = sub.add_parser("snapshot", help="修改外部受管技能前建立干净的 base.snapshot 基准快照")
    p_snap.add_argument("skill_id")
    p_snap.add_argument("--force-refresh", action="store_true", help="强制用当前目录刷新基准快照")
    p_snap.add_argument("--allow-drifted-base", action="store_true", help="允许在已手工漂移状态下建立检查点快照")

    p_patch = sub.add_parser("gen-patch", help="基于 base.snapshot 与当前目录生成 local.patch")
    p_patch.add_argument("skill_id")

    p_rec = sub.add_parser("record-mod", help="生成补丁、写入 modifications.yaml 并标记为 locally_modified")
    p_rec.add_argument("skill_id")
    p_rec.add_argument("--reason", required=True, help="一句话说明修改意图与背景（用于未来三方合并）")
    p_rec.add_argument("--by", default="user_via_agent", choices=["user_via_agent", "manual_drift_reconciled"])
    p_rec.add_argument("--pref", default="ask_user", choices=["ask_user", "keep_local", "accept_upstream"])
    p_rec.add_argument("--baseline-dir", default="", help="追认手工漂移时可选提供干净上游源目录补齐 base.snapshot")

    p_sup = sub.add_parser("stage-update", help="拉取上游新版至暂存区，拦截未追认漂移并检测三方冲突")
    p_sup.add_argument("skill_id")
    p_sup.add_argument("new_source_path", help="上游新版本技能目录")
    p_sup.add_argument("--force", action="store_true", help="强制对 local_fork 执行比对")

    p_3w = sub.add_parser("three-way", help="输出 base.snapshot / vault / upstream_new 三方对比报告")
    p_3w.add_argument("skill_id")
    p_3w.add_argument("--staged-new", default="", help="可选覆盖暂存上游目录路径")
    p_3w.add_argument("--prepare-draft", default="", help="可选输出自动合并非冲突文件后的草稿目录路径")

    p_app = sub.add_parser("apply-update", help="按用户选定策略执行更新落盘（含 --dry-run 与 --confirm 门禁）")
    p_app.add_argument("skill_id")
    p_app.add_argument(
        "--strategy",
        required=True,
        choices=["fast_forward", "merged", "accept_upstream", "keep_local", "fork"],
    )
    p_app.add_argument("--staged-new", default="")
    p_app.add_argument("--merged-dir", default="", help="当 strategy=merged 时提供合并后的目录路径")
    p_app.add_argument("--reason", default="", help="合并后更新的修改原因备注")
    p_app.add_argument("--dry-run", action="store_true")
    p_app.add_argument("--confirm", action="store_true")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args(normalize_cli_global_flags(sys.argv[1:]))
    cp = ControlPlane(args.root)

    dispatch = {
        "snapshot": cmd_snapshot,
        "gen-patch": cmd_gen_patch,
        "record-mod": cmd_record_mod,
        "stage-update": cmd_stage_update,
        "three-way": cmd_three_way,
        "apply-update": cmd_apply_update,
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
