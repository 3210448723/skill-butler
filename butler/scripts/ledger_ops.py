#!/usr/bin/env python3
"""Skill Butler 台账与多级渐进披露引擎：支持预设/动态三级+分类、30+分类裂变、套件主变体筛选、宿主原生只读保护与同簇必问消歧。"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from core import (
    HASH_IGNORED_NAMES,
    ControlPlane,
    Taxonomy,
    _child_map,
    atomic_write_json,
    atomic_write_text,
    atomic_write_yaml,
    bundled_repo_root,
    compute_tree_hash,
    create_dir_link,
    emit_output,
    is_dir_link,
    load_json,
    load_yaml,
    normalize_cli_global_flags,
    parse_skill_frontmatter,
    read_link_target,
    remove_dir_link,
    scan_host_builtin_skills,
    tokenize_terms,
    utc_now_iso,
)

def empty_registry() -> dict[str, Any]:
    return {"schema_version": "1.2", "suites": {}, "skills": {}}


def load_registry(cp: ControlPlane) -> dict[str, Any]:
    reg = load_json(cp.registry_path, default=empty_registry())
    reg.setdefault("schema_version", "1.2")
    reg.setdefault("suites", {})
    reg.setdefault("skills", {})
    return reg


def load_agent_targets(cp: ControlPlane) -> dict[str, Path]:
    """优先读取控制面 agents.json，其次从分层配置文件读取受管 Agent 路径映射。"""
    if not cp.agents_config_path.exists():
        return cp.default_agent_targets()
    raw = load_json(cp.agents_config_path, default={})
    targets_raw = raw.get("targets", raw) if isinstance(raw, dict) else {}
    if "profiles" in targets_raw and isinstance(targets_raw.get("profiles"), dict):
        targets_raw = {k: v for k, v in targets_raw.items() if k != "profiles" and isinstance(v, str)}
    return {k: Path(v).expanduser().resolve() for k, v in targets_raw.items() if isinstance(v, str)}


def copy_clean_skill_tree(src: Path, dst: Path) -> None:
    """复制技能目录并剔除 .git 与运行缓存，保持入库资产纯净。"""
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(
        src,
        dst,
        symlinks=False,
        ignore=shutil.ignore_patterns(*HASH_IGNORED_NAMES, "*.pyc", "*.pyo"),
    )


def infer_suite_entrypoints(skill_ids: list[str]) -> list[str]:
    """基于总控/流水线命名模式自动推断套件推荐入口技能（当未显式指定 entrypoints 时自动兜底，最多取 5 项）。"""
    ranked: list[tuple[int, str]] = []
    for sid in sorted(set(skill_ids)):
        low = sid.lower()
        if low.endswith("-pipeline") or low == "pipeline":
            ranked.append((0, sid))
        elif low.endswith(("-orchestrator", "-router", "-hub", "-workflow")):
            ranked.append((1, sid))
    ranked.sort()
    return [sid for _, sid in ranked[:5]]


def suite_has_companion_runtime(src: Path) -> bool:
    """检测多技能仓库顶层是否附带供外部指针或子脚本调用的伴生运行时目录（如 tools/、mcp-servers/、scripts/）。"""
    for sub_name in ("tools", "mcp-servers", "scripts", "bin"):
        if (src / sub_name).is_dir():
            return True
    return False


def analyze_conflicts_and_similarity(
    cp: ControlPlane,
    reg: dict[str, Any],
    canonical_name: str,
    description: str,
    tags: list[str],
    tree_hash: str,
    source_ref: str,
) -> dict[str, Any]:
    """执行入库前四重比对：宿主内置技能重名预警、完全重复检测、同源/异源同名检测与高相似度簇检测。"""
    exact_duplicates: list[str] = []
    homonyms: list[dict[str, str]] = []
    similar_candidates: list[dict[str, Any]] = []

    host_builtins = scan_host_builtin_skills(load_agent_targets(cp), cp.protected_entries)
    builtin_hits = host_builtins.get(canonical_name, [])

    cand_tokens = tokenize_terms(f"{canonical_name} {' '.join(tags)} {description}")

    for sid, entry in reg["skills"].items():
        if entry.get("status") == "archived":
            continue
        existing_cname = entry.get("canonical_name") or sid
        if entry.get("local_hash") == tree_hash:
            exact_duplicates.append(sid)

        if sid == canonical_name or existing_cname == canonical_name:
            same_src = bool(source_ref and entry.get("source_ref") == source_ref)
            homonyms.append(
                {
                    "skill_id": sid,
                    "canonical_name": existing_cname,
                    "relation": "same_source_variant" if same_src else "different_source_homonym",
                    "source_ref": entry.get("source_ref", ""),
                }
            )
            continue

        target_tokens = tokenize_terms(
            f"{existing_cname} {' '.join(entry.get('tags', []))} {entry.get('description', '')}"
        )
        if cand_tokens and target_tokens:
            union = cand_tokens | target_tokens
            score = len(cand_tokens & target_tokens) / len(union) if union else 0.0
            if score >= cp.similarity_warn_threshold:
                similar_candidates.append(
                    {
                        "skill_id": sid,
                        "category": entry.get("category"),
                        "similarity": round(score, 3),
                        "routing_hint": entry.get("routing_hint", ""),
                    }
                )

    similar_candidates.sort(key=lambda x: x["similarity"], reverse=True)
    return {
        "host_builtin_collisions": builtin_hits,
        "exact_duplicates": exact_duplicates,
        "homonyms": homonyms,
        "similar_skills": similar_candidates[:5],
    }


def detect_suite_variants(src: Path) -> dict[str, Any]:
    """基于集合重叠度识别多技能仓库内的平行宿主变体容器（同时兼容同级 skills-codex/ 与嵌套 skills/skills-codex/ 结构）。"""
    raw_containers: dict[str, list[dict[str, str]]] = {}

    for sm in sorted(src.rglob("SKILL.md")):
        rel_parts = sm.relative_to(src).parts
        if any(p in HASH_IGNORED_NAMES for p in rel_parts[:-1]):
            continue
        if any(p.startswith(".") and p not in (".claude", ".codex", ".cursor", ".agents") for p in rel_parts[:-1]):
            continue

        sdir = sm.parent
        container = "." if len(rel_parts) == 2 else sdir.parent.relative_to(src).as_posix()
        fm = parse_skill_frontmatter(sm)
        raw_containers.setdefault(container, []).append(
            {
                "name": fm["name"],
                "folder_name": sdir.name,
                "relative_dir": sdir.relative_to(src).as_posix(),
                "container": container,
                "description": fm["description"][:120],
            }
        )

    # 第一步：识别相互之间存在显著同名技能重叠的容器对（平行变体对），不重叠的子目录则属于同一主变体下的功能子分类
    c_names = {c: {it["name"] for it in items} for c, items in raw_containers.items()}
    conflicting_containers: set[str] = set()
    clist = sorted(raw_containers.keys())
    for i in range(len(clist)):
        for j in range(i + 1, len(clist)):
            a, b = clist[i], clist[j]
            ov = len(c_names[a] & c_names[b])
            smaller = min(len(c_names[a]), len(c_names[b]))
            if smaller > 0 and (ov >= 2 or ov / smaller >= 0.5):
                conflicting_containers.add(a)
                conflicting_containers.add(b)

    variant_buckets: dict[str, list[dict[str, str]]] = {}
    for container, items in sorted(raw_containers.items()):
        parts = container.split("/")
        if container in conflicting_containers:
            vroot = container
            nat_cat = "general"
        elif container == ".":
            vroot = "."
            nat_cat = "general"
        elif parts[0] in (".claude", ".codex", ".cursor", ".agents") and len(parts) >= 2:
            vroot = f"{parts[0]}/{parts[1]}"
            nat_cat = "/".join(parts[2:]) or "general"
        else:
            vroot = parts[0]
            nat_cat = "/".join(parts[1:]) or "general"

        for it in items:
            variant_buckets.setdefault(vroot, []).append(
                {
                    "name": it["name"],
                    "folder_name": it["folder_name"],
                    "relative_dir": it["relative_dir"],
                    "native_category": nat_cat,
                    "description": it["description"],
                }
            )

    bucket_names = {vr: {item["name"] for item in items} for vr, items in variant_buckets.items()}
    parallel_groups: list[tuple[str, str, int]] = []
    vroots = sorted(variant_buckets.keys())
    for i in range(len(vroots)):
        for j in range(i + 1, len(vroots)):
            a, b = vroots[i], vroots[j]
            overlap = len(bucket_names[a] & bucket_names[b])
            smaller = min(len(bucket_names[a]), len(bucket_names[b]))
            if smaller > 0 and (overlap >= 2 or overlap / smaller >= 0.5):
                parallel_groups.append((a, b, overlap))

    has_parallel = len(parallel_groups) > 0
    recommended = None
    if vroots:
        if "skills" in variant_buckets:
            recommended = "skills"
        elif "." in variant_buckets:
            recommended = "."
        else:
            recommended = max(vroots, key=lambda k: len(variant_buckets[k]))

    return {
        "variant_buckets": variant_buckets,
        "has_parallel_variants": has_parallel,
        "parallel_overlaps": [
            {"variant_a": a, "variant_b": b, "overlapping_skills": ov} for a, b, ov in parallel_groups
        ],
        "recommended_primary_variant": recommended,
    }


def compute_fission_alerts(reg: dict[str, Any], taxonomy: Taxonomy, threshold: int | None = None) -> list[dict[str, Any]]:
    """检查各分类节点（含父级聚合与直属落点）是否达到 30+ 分类裂变阈值，并给出标签聚类裂变建议；成套技能集成员默认不参与裂变。"""
    limit = threshold if threshold is not None else taxonomy.fission_threshold
    direct_counts: dict[str, list[dict[str, Any]]] = {}

    for sid, entry in reg["skills"].items():
        if entry.get("status") == "archived":
            continue
        if entry.get("suite_id"):
            continue
        cat = entry.get("category", "")
        if cat:
            direct_counts.setdefault(cat, []).append({"id": sid, "tags": entry.get("tags", [])})

    alerts: list[dict[str, Any]] = []
    for cat, members in sorted(direct_counts.items()):
        if len(members) >= limit:
            tag_counter: Counter[str] = Counter()
            for m in members:
                tag_counter.update(m["tags"])
            existing_children: list[str] = []
            try:
                existing_children = list(taxonomy.children_of(cat).keys())
            except ValueError:
                pass
            alerts.append(
                {
                    "category": cat,
                    "direct_skill_count": len(members),
                    "threshold": limit,
                    "existing_subcategories": existing_children,
                    "suggested_tag_clusters": [t for t, _ in tag_counter.most_common(6)],
                    "advice": (
                        f"节点 '{cat}' 直属技能已达 {len(members)} 个（>= {limit}）："
                        + (
                            f"可直接通过 reclassify 下沉至既有子类 {existing_children}，或用 add-category 动态注册新子类。"
                            if existing_children
                            else "建议结合高频标签簇使用 add-category 动态裂变出下一级子类并通过 reclassify 迁移。"
                        )
                    ),
                }
            )
    return alerts


def _deploy_butler_runtime(cp: ControlPlane) -> bool:
    """将管家引擎代码与按需手册幂等同步至控制面 butler/ 目录（严格排除本地脱敏配置 local.yaml 与运行缓存）。"""
    src_butler = bundled_repo_root().resolve()
    dst_butler = cp.butler_dir.resolve()
    if src_butler == dst_butler or not (src_butler / "SKILL.md").is_file():
        return False

    if dst_butler.exists():
        shutil.rmtree(dst_butler)
    shutil.copytree(
        src_butler,
        dst_butler,
        symlinks=False,
        ignore=shutil.ignore_patterns(
            *HASH_IGNORED_NAMES,
            "*.pyc",
            "*.pyo",
            "local.yaml",
            "*.local.yaml",
            "*.local.yml",
            "*.local.json",
        ),
    )
    return True


def cmd_init(cp: ControlPlane, args: argparse.Namespace) -> None:
    """初始化控制面全量隔离目录、部署管家运行时、初始化三级分类规范与空白台账。"""
    for d in (
        cp.ledger_dir,
        cp.views_dir,
        cp.staging_dir,
        cp.vault_dir,
        cp.shared_dir,
        cp.suites_dir,
        cp.sources_dir,
        cp.patches_dir,
        cp.archive_dir,
    ):
        d.mkdir(parents=True, exist_ok=True)

    deployed = _deploy_butler_runtime(cp)

    default_tax = bundled_repo_root() / "config" / "taxonomy.yaml"
    if not cp.taxonomy_path.exists() and default_tax.exists():
        shutil.copyfile(default_tax, cp.taxonomy_path)

    if not cp.registry_path.exists():
        atomic_write_json(cp.registry_path, empty_registry())
    if not cp.modifications_path.exists():
        atomic_write_yaml(cp.modifications_path, {})

    rebuild_derived_views(cp)
    emit_output(
        {"status": "initialized", "control_plane": str(cp.root), "butler_runtime_deployed": deployed},
        args.json,
    )


def cmd_add_category(cp: ControlPlane, args: argparse.Namespace) -> None:
    """通过命令行动态注册第三级（或裂变后的更深层级/新二级）分类节点并更新 taxonomy.yaml。"""
    taxonomy = Taxonomy.load(cp)
    created = taxonomy.add_category(args.category_path, args.title, args.summary)
    emit_output(
        {
            "status": "category_added",
            "category": created,
            "full_title": taxonomy.describe(created),
            "taxonomy_file": str(cp.taxonomy_path),
        },
        args.json,
    )


def cmd_reclassify(cp: ControlPlane, args: argparse.Namespace) -> None:
    """支持分类裂变下沉与重归类：移动 vault 目录、自动修复已挂载软链目标并刷新视图。"""
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")

    entry = reg["skills"][args.skill_id]
    if entry.get("status") == "archived":
        raise ValueError(f"技能 '{args.skill_id}' 处于归档状态，请先 restore 后再重归类。")

    taxonomy = Taxonomy.load(cp)
    parts = taxonomy.validate(args.category)
    new_cat = "/".join(parts)
    old_cat = entry.get("category", "")

    old_phys = cp.resolve_path(entry["vault_path"])
    # 若属于成套技能集，物理目录保持在 vault/suites/<suite_id> 内聚不变，仅更新功能映射类目
    if entry.get("suite_id"):
        new_phys = old_phys
    else:
        new_phys = cp.vault_dir.joinpath(*parts, args.skill_id)

    if args.dry_run:
        emit_output(
            {
                "status": "dry_run",
                "skill_id": args.skill_id,
                "old_category": old_cat,
                "new_category": new_cat,
                "old_path": str(old_phys),
                "new_path": str(new_phys),
                "mounted_agents_to_relink": entry.get("mounted_agents", []),
            },
            args.json,
        )
        return

    if new_phys != old_phys:
        if new_phys.exists():
            raise FileExistsError(f"目标归档路径已存在: {new_phys}")
        new_phys.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old_phys), str(new_phys))

        # 若该技能正挂载在各 Agent 目录中，自动重连软链/Junction 至新路径
        agent_map = load_agent_targets(cp)
        for ag_name in entry.get("mounted_agents", []):
            if ag_name in agent_map:
                link_path = agent_map[ag_name] / args.skill_id
                if is_dir_link(link_path) and read_link_target(link_path) == old_phys:
                    remove_dir_link(link_path)
                    create_dir_link(new_phys, link_path)

    entry["category"] = new_cat
    entry["vault_path"] = cp.to_logical_path(new_phys)
    entry["is_meta_skill"] = bool(entry.get("is_meta_skill") or parts[0] == "meta")
    entry["last_updated_at"] = utc_now_iso()

    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)
    emit_output(
        {"status": "reclassified", "skill_id": args.skill_id, "old_category": old_cat, "new_category": new_cat},
        args.json,
    )


def cmd_reclassify_suite(cp: ControlPlane, args: argparse.Namespace) -> None:
    """按套件统一重归类：原子更新全部成员的 category 与套件 default_category，套件物理目录内聚不变。"""
    reg = load_registry(cp)
    suite_id = args.suite_id.strip()
    if suite_id not in reg["suites"]:
        raise KeyError(f"未知的 suite_id: {suite_id}")

    taxonomy = Taxonomy.load(cp)
    new_cat = "/".join(taxonomy.validate(args.category))
    old_default = reg["suites"][suite_id].get("default_category")
    members = [(sid, entry) for sid, entry in reg["skills"].items() if entry.get("suite_id") == suite_id]
    active = [(sid, entry) for sid, entry in members if entry.get("status") != "archived"]
    archived = [(sid, entry) for sid, entry in members if entry.get("status") == "archived"]
    changes = [
        {"skill_id": sid, "old_category": entry.get("category"), "new_category": new_cat}
        for sid, entry in members
        if entry.get("category") != new_cat
    ]

    if args.dry_run:
        emit_output(
            {
                "status": "dry_run",
                "suite_id": suite_id,
                "old_default_category": old_default,
                "new_default_category": new_cat,
                "member_total": len(members),
                "active_count": len(active),
                "archived_count": len(archived),
                "changed_count": len(changes),
                "changes": changes,
            },
            args.json,
        )
        return

    now = utc_now_iso()
    for sid, entry in members:
        if entry.get("category") != new_cat:
            entry["category"] = new_cat
            entry["is_meta_skill"] = bool(entry.get("is_meta_skill") or new_cat.startswith("meta/"))
            entry["last_updated_at"] = now
    reg["suites"][suite_id]["default_category"] = new_cat
    reg["suites"][suite_id].pop("preserve_native_taxonomy", None)
    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)
    emit_output(
        {
            "status": "suite_reclassified",
            "suite_id": suite_id,
            "old_default_category": old_default,
            "new_default_category": new_cat,
            "member_total": len(members),
            "active_count": len(active),
            "archived_count": len(archived),
            "changed_count": len(changes),
        },
        args.json,
    )


def cmd_inspect_source(cp: ControlPlane, args: argparse.Namespace) -> None:
    """只读探测候选源：识别单技能、多技能套件（Suite）、平行多宿主变体目录以及宿主原生技能撞名预警。"""
    src = Path(args.source_path).expanduser().resolve()
    if not src.exists():
        raise FileNotFoundError(f"候选路径不存在: {src}")

    reg = load_registry(cp)
    root_skill_md = src / "SKILL.md"

    if root_skill_md.is_file():
        fm = parse_skill_frontmatter(root_skill_md)
        thash = compute_tree_hash(src)
        precheck = analyze_conflicts_and_similarity(
            cp, reg, fm["name"], fm["description"], [], thash, args.source_ref or ""
        )
        emit_output(
            {
                "detected_kind": "single_skill",
                "name": fm["name"],
                "description": fm["description"],
                "tree_hash": thash,
                "precheck": precheck,
                "recommendation": "单技能资产：请执行 stage 暂存后，按 taxonomy.yaml 选择多级分类路径入库。",
            },
            args.json,
        )
        return

    vinfo = detect_suite_variants(src)
    buckets = vinfo["variant_buckets"]
    total_found = sum(len(v) for v in buckets.values())
    if total_found == 0:
        raise ValueError(f"在 '{src}' 中未发现任何合法的 SKILL.md。")

    shared_candidates: list[str] = []
    scan_roots = [src] + ([src / vr for vr in buckets if vr != "." and (src / vr).is_dir()])
    for sroot in scan_roots:
        for sub in sorted(sroot.iterdir()):
            if sub.is_dir() and not sub.name.startswith(".") and sub.name not in ("skills", "docs", "tests"):
                if not any(sub.rglob("SKILL.md")):
                    rel_s = sub.relative_to(src).as_posix()
                    if rel_s not in shared_candidates:
                        shared_candidates.append(rel_s)

    variant_summary = {
        vr: {
            "skill_count": len(items),
            "native_categories": sorted({it["native_category"] for it in items}),
            "sample_skills": [it["name"] for it in items[:8]],
        }
        for vr, items in sorted(buckets.items())
    }

    rec_msg = (
        f"检测到包含平行多宿主变体的集合仓库（共 {len(buckets)} 套变体目录，推荐主变体 '{vinfo['recommended_primary_variant']}'）！"
        "请使用 Suite Variant Filter（import-suite --variant <主目录>）仅激活一套主变体进入检索索引，其余变体保留在 sources/ 备查。"
        if vinfo["has_parallel_variants"]
        else "检测到自带目录体系的多技能集合（Skill Suite）：建议优先通过 register-suite / import-suite 让其自成一类纳管。"
    )

    primary_key = vinfo["recommended_primary_variant"]
    primary_count = len(buckets.get(primary_key, [])) if primary_key else total_found
    emit_output(
        {
            "detected_kind": "skill_suite" if total_found >= 2 else "single_nested_skill",
            "suite_candidate_id": re.sub(r"[^a-z0-9_-]+", "-", src.name.lower()).strip("-"),
            "skill_count": primary_count,
            "total_skill_files": total_found,
            "has_parallel_variants": vinfo["has_parallel_variants"],
            "recommended_primary_variant": vinfo["recommended_primary_variant"],
            "parallel_overlaps": vinfo["parallel_overlaps"],
            "variants": variant_summary,
            "shared_dir_candidates": shared_candidates,
            "recommendation": rec_msg,
        },
        args.json,
    )


def cmd_register_suite(cp: ControlPlane, args: argparse.Namespace) -> None:
    """在台账中注册或更新一等公民成套技能集（Skill Suite），并可选导入套件级共享资源目录。"""
    reg = load_registry(cp)
    suite_id = args.suite_id.strip()
    if not re.match(r"^[a-z0-9][a-z0-9_-]*$", suite_id):
        raise ValueError(f"suite_id '{suite_id}' 格式非法，仅允许小写字母、数字、连字符与下划线。")

    suite_root = cp.suites_dir / suite_id
    suite_root.mkdir(parents=True, exist_ok=True)

    shared_names: list[str] = list(reg["suites"].get(suite_id, {}).get("shared_dirs", []))
    for raw_shared in args.shared_dir or []:
        shared_src = Path(raw_shared).expanduser().resolve()
        if not shared_src.is_dir():
            raise NotADirectoryError(f"指定的套件共享目录不存在: {shared_src}")
        dest = suite_root / shared_src.name
        copy_clean_skill_tree(shared_src, dest)
        if shared_src.name not in shared_names:
            shared_names.append(shared_src.name)

    entrypoints = [x.strip() for x in (args.entrypoints or "").split(",") if x.strip()]
    prev = reg["suites"].get(suite_id, {})
    raw_cat = (getattr(args, "category", "") or "").strip()
    if raw_cat:
        default_category = "/".join(Taxonomy.load(cp).validate(raw_cat))
    elif prev.get("default_category"):
        default_category = prev.get("default_category")
    else:
        member_cats = {
            e.get("category")
            for e in reg["skills"].values()
            if e.get("suite_id") == suite_id and e.get("status") != "archived" and e.get("category")
        }
        default_category = next(iter(member_cats)) if len(member_cats) == 1 else None
    reg["suites"][suite_id] = {
        **prev,
        "title": args.title or prev.get("title") or suite_id,
        "source_type": args.source_type or prev.get("source_type") or "external_git",
        "source_ref": args.source_ref or prev.get("source_ref") or suite_id,
        "description": args.description or prev.get("description") or "",
        "vault_root": cp.to_logical_path(suite_root),
        "primary_variant": prev.get("primary_variant", "default"),
        "unindexed_variants": prev.get("unindexed_variants", []),
        "agent_variants": prev.get("agent_variants", {}),
        "sources_backup_path": prev.get("sources_backup_path"),
        "canonical_repo_path": prev.get("canonical_repo_path"),
        "shared_dirs": shared_names,
        "entrypoints": entrypoints or prev.get("entrypoints", []),
        "default_category": default_category,
        "installed_at": prev.get("installed_at") or utc_now_iso(),
    }
    reg["suites"][suite_id].pop("preserve_native_taxonomy", None)
    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)
    emit_output(
        {"status": "suite_registered", "suite_id": suite_id, "shared_dirs": shared_names, "default_category": default_category},
        args.json,
    )


def _ensure_suite_shared_links(suite_root: Path, skill_parent: Path, shared_dirs: list[str]) -> list[str]:
    """当套件技能位于子分类目录时，自动在同级补齐共享目录联接，确保 ../shared-references 等相对路径零改动可用。"""
    linked: list[str] = []
    if skill_parent.resolve() == suite_root.resolve():
        return linked
    for sname in shared_dirs:
        master = suite_root / sname
        sibling = skill_parent / sname
        if master.is_dir() and not sibling.exists() and not is_dir_link(sibling):
            create_dir_link(master, sibling)
            linked.append(sibling.as_posix())
    return linked


def cmd_import_suite(cp: ControlPlane, args: argparse.Namespace) -> None:
    """执行带主变体筛选器（Suite Variant Filter）的套件导入：仅主变体入检索索引，其余平行宿主变体留存 sources/ 备查。"""
    src = Path(args.source_path).expanduser().resolve()
    if not src.is_dir():
        raise NotADirectoryError(f"套件源目录不存在: {src}")

    vinfo = detect_suite_variants(src)
    buckets = vinfo["variant_buckets"]
    if not buckets:
        raise ValueError(f"未在 '{src}' 中检测到任何有效技能。")

    chosen_variant = (args.variant or "").strip()
    if not chosen_variant:
        if vinfo["has_parallel_variants"]:
            raise ValueError(
                f"套件主变体门禁拦截：检测到多个平行宿主变体目录 {list(buckets.keys())}！"
                f"请通过 --variant 指定唯一激活的主变体（推荐 '{vinfo['recommended_primary_variant']}'），其余变体将自动留存 sources/ 备查。"
            )
        chosen_variant = next(iter(buckets.keys()))

    if chosen_variant not in buckets:
        raise ValueError(f"指定的变体目录 '{chosen_variant}' 不存在；可选变体: {list(buckets.keys())}")

    taxonomy = Taxonomy.load(cp)
    default_cat = "/".join(taxonomy.validate(args.default_category))
    cat_map: dict[str, str] = {}
    if args.category_map:
        raw_map = load_json(Path(args.category_map).expanduser().resolve())
        for k, v in raw_map.items():
            cat_map[k] = "/".join(taxonomy.validate(v))

    # 解析可选的按宿主绑定备用变体（如 --agent-variant codex=skills-codex）
    agent_variants_cfg: dict[str, str] = {}
    for pair in args.agent_variant or []:
        if "=" not in pair:
            raise ValueError(f"--agent-variant '{pair}' 格式错误，应为 '<agent>=<variant_dir>'。")
        ag, vr = [x.strip() for x in pair.split("=", 1)]
        if vr not in buckets:
            raise ValueError(f"绑定给 '{ag}' 的变体 '{vr}' 不在可选变体 {list(buckets.keys())} 中。")
        agent_variants_cfg[ag] = vr

    other_variants = [vr for vr in buckets if vr != chosen_variant]
    suite_id = args.suite.strip()

    if args.dry_run:
        emit_output(
            {
                "status": "dry_run",
                "suite_id": suite_id,
                "activated_primary_variant": chosen_variant,
                "skills_to_index_count": len(buckets[chosen_variant]),
                "unindexed_variants_to_sources": other_variants,
                "agent_variant_bindings": agent_variants_cfg,
                "default_category": default_cat,
            },
            args.json,
        )
        return

    reg = load_registry(cp)
    suite_root = cp.suites_dir / suite_id
    suite_root.mkdir(parents=True, exist_ok=True)
    suite_sources_dir = cp.sources_dir / suite_id

    # 将未被选为主干的其他宿主变体目录存入 sources/<suite_id>/ 备查，绝不污染 catalog.json；
    # 若该套件同时附带 tools/、mcp-servers/ 等伴生运行时目录，同步留存完整规范仓树至 sources/<suite_id>/repo 供外部指针调用
    saved_agent_variants: dict[str, str] = {}
    canonical_repo_logical: str | None = None
    if suite_has_companion_runtime(src):
        suite_repo_dst = suite_sources_dir / "repo"
        suite_sources_dir.mkdir(parents=True, exist_ok=True)
        copy_clean_skill_tree(src, suite_repo_dst)
        canonical_repo_logical = cp.to_logical_path(suite_repo_dst)

    if other_variants:
        suite_sources_dir.mkdir(parents=True, exist_ok=True)
        for vr in other_variants:
            v_src = src / vr
            v_dst = suite_sources_dir / vr.replace("/", "__")
            if v_src.is_dir():
                copy_clean_skill_tree(v_src, v_dst)

    for ag, vr in agent_variants_cfg.items():
        if vr == chosen_variant:
            saved_agent_variants[ag] = cp.to_logical_path(suite_root)
        else:
            saved_agent_variants[ag] = cp.to_logical_path(suite_sources_dir / vr.replace("/", "__"))

    # 自动识别并拷入主变体同级或仓库顶层的共享资源目录（遵循配置 suite_shared_dir_names 约定）
    shared_names: list[str] = []
    v_root_dir = src if chosen_variant == "." else (src / chosen_variant)
    for cand_parent in ({src, v_root_dir}):
        for sub in sorted(cand_parent.iterdir()):
            if sub.is_dir() and sub.name in cp.suite_shared_dir_names:
                copy_clean_skill_tree(sub, suite_root / sub.name)
                if sub.name not in shared_names:
                    shared_names.append(sub.name)

    for extra_sh in args.shared_dir or []:
        sh_path = Path(extra_sh).expanduser().resolve()
        if sh_path.is_dir():
            copy_clean_skill_tree(sh_path, suite_root / sh_path.name)
            if sh_path.name not in shared_names:
                shared_names.append(sh_path.name)

    explicit_eps = [x.strip() for x in (args.entrypoints or "").split(",") if x.strip()]
    now = utc_now_iso()
    reg["suites"][suite_id] = {
        "title": args.title or suite_id,
        "source_type": "external_git",
        "source_ref": args.source_ref or src.name,
        "description": args.description,
        "vault_root": cp.to_logical_path(suite_root),
        "primary_variant": chosen_variant,
        "unindexed_variants": other_variants,
        "agent_variants": saved_agent_variants,
        "sources_backup_path": cp.to_logical_path(suite_sources_dir) if (other_variants or canonical_repo_logical) else None,
        "canonical_repo_path": canonical_repo_logical,
        "shared_dirs": shared_names,
        "entrypoints": explicit_eps,
        "default_category": default_cat,
        "installed_at": now,
    }

    imported_ids: list[str] = []
    for item in buckets[chosen_variant]:
        s_src = src / item["relative_dir"]
        cname = item["name"]
        final_id = f"{suite_id}--{cname}" if cname in reg["skills"] else cname
        dest_dir = suite_root / final_id
        copy_clean_skill_tree(s_src, dest_dir)

        thash = compute_tree_hash(dest_dir)
        fm = parse_skill_frontmatter(dest_dir / "SKILL.md")
        mapped_cat = cat_map.get(cname) or cat_map.get(item["folder_name"]) or default_cat
        conflict_grp = cname if final_id != cname else None
        hint = f"属于套件 {suite_id} 的标准工作流节点" if final_id != cname else ""
        if final_id != cname and cname in reg["skills"] and not reg["skills"][cname].get("conflict_group"):
            reg["skills"][cname]["conflict_group"] = cname

        reg["skills"][final_id] = {
            "canonical_name": cname,
            "source_type": "external_git",
            "source_ref": f"{args.source_ref or src.name}@{item['relative_dir']}",
            "origin_skill_id": None,
            "status": "vaulted",
            "residency": "on_demand",
            "residency_reason": "",
            "mounted_agents": [],
            "category": mapped_cat,
            "suite_id": suite_id,
            "tags": [suite_id],
            "description": fm["description"],
            "routing_hint": hint,
            "conflict_group": conflict_grp,
            "role_in_cluster": "primary",
            "superseded_by": None,
            "is_meta_skill": mapped_cat.startswith("meta/"),
            "vault_path": cp.to_logical_path(dest_dir),
            "upstream_hash": thash,
            "local_hash": thash,
            "installed_at": now,
            "last_updated_at": now,
            "usage_count": 0,
            "last_used_at": None,
        }
        imported_ids.append(final_id)

    if not reg["suites"][suite_id]["entrypoints"]:
        reg["suites"][suite_id]["entrypoints"] = infer_suite_entrypoints(imported_ids)

    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)
    fission = compute_fission_alerts(reg, taxonomy)
    emit_output(
        {
            "status": "suite_imported",
            "suite_id": suite_id,
            "activated_variant": chosen_variant,
            "imported_count": len(imported_ids),
            "unindexed_variants_in_sources": other_variants,
            "shared_dirs": shared_names,
            "fission_alerts": fission,
        },
        args.json,
    )


def cmd_stage(cp: ControlPlane, args: argparse.Namespace) -> None:
    """将待安装技能拉入隔离 staging/ 沙箱，校验 SKILL.md 并输出宿主撞名/同名/重复/相似冲突报告。"""
    src = Path(args.source_path).expanduser().resolve()
    skill_md = src / "SKILL.md"
    if not skill_md.is_file():
        raise ValueError(f"准入拦截：'{src}' 根目录缺少 SKILL.md。若为多技能集合仓库，请使用 inspect-source 与 import-suite。")

    fm = parse_skill_frontmatter(skill_md)
    staged_id = (args.id or fm["name"] or src.name).strip()
    dest = cp.staging_dir / staged_id
    copy_clean_skill_tree(src, dest)

    thash = compute_tree_hash(dest)
    reg = load_registry(cp)
    precheck = analyze_conflicts_and_similarity(
        cp, reg, fm["name"], fm["description"], [], thash, args.source_ref or ""
    )
    emit_output(
        {
            "status": "staged",
            "staged_id": staged_id,
            "canonical_name": fm["name"],
            "description": fm["description"],
            "staging_path": str(dest),
            "tree_hash": thash,
            "precheck": precheck,
        },
        args.json,
    )


def cmd_commit(cp: ControlPlane, args: argparse.Namespace) -> None:
    """校验多级分类（L2/L3+）与同名消歧约束，将技能从 staging/ 原子迁入 vault/ 并检查 30+ 分类裂变。"""
    staged_dir = cp.staging_dir / args.staged_id
    if not staged_dir.is_dir() or not (staged_dir / "SKILL.md").is_file():
        raise FileNotFoundError(f"暂存区不存在有效技能 '{args.staged_id}'，请先执行 stage。")

    taxonomy = Taxonomy.load(cp)
    cat_parts = taxonomy.validate(args.category)
    canonical_category = "/".join(cat_parts)

    if args.residency == "always_on" and not (args.residency_reason or "").strip():
        raise ValueError("设置 residency='always_on'（横切全流程常驻）时，必须通过 --residency-reason 填写常驻理由。")

    reg = load_registry(cp)
    fm = parse_skill_frontmatter(staged_dir / "SKILL.md")
    canonical_name = fm["name"]
    final_id = (args.id or args.staged_id).strip()

    if final_id in reg["skills"]:
        raise ValueError(
            f"台账中已存在 skill_id='{final_id}'。若为更新请走更新流；若为异源同名技能，请用 --id '<namespace>--{canonical_name}' 消歧。"
        )

    thash = compute_tree_hash(staged_dir)
    if not args.allow_duplicate:
        dups = [
            sid
            for sid, item in reg["skills"].items()
            if item.get("status") != "archived" and item.get("local_hash") == thash
        ]
        if dups:
            raise ValueError(f"重复资产拦截：待入库技能与已纳管技能 {dups} 目录哈希完全一致，无需重复入库。")

    homonym_peers = [
        sid
        for sid, item in reg["skills"].items()
        if item.get("status") != "archived" and (item.get("canonical_name") == canonical_name or sid == canonical_name)
    ]
    conflict_group = (args.conflict_group or "").strip() or None
    routing_hint = (args.routing_hint or "").strip()

    if homonym_peers:
        if final_id == canonical_name or "--" not in final_id:
            raise ValueError(
                f"异源同名冲突：库内已存在同名技能 {homonym_peers}。请使用带命名空间的 --id（如 '<source>--{canonical_name}'）区分。"
            )
        if not routing_hint:
            raise ValueError(f"异源同名冲突：存在同名技能 {homonym_peers} 时，必须提供 --routing-hint 说明路由区分边界。")
        conflict_group = conflict_group or canonical_name
        for peer_id in homonym_peers:
            if not reg["skills"][peer_id].get("conflict_group"):
                reg["skills"][peer_id]["conflict_group"] = conflict_group

    host_builtins = scan_host_builtin_skills(load_agent_targets(cp)).get(canonical_name, [])

    suite_id = (args.suite or "").strip() or None
    shared_links: list[str] = []

    if suite_id:
        if suite_id not in reg["suites"]:
            raise ValueError(f"未注册的套件 '{suite_id}'，请先执行 register-suite。")
        suite_root = cp.suites_dir / suite_id
        dest_parent = suite_root
        dest_dir = suite_root / final_id
    else:
        dest_parent = cp.vault_dir.joinpath(*cat_parts)
        dest_dir = dest_parent / final_id

    if dest_dir.exists():
        raise FileExistsError(f"目标归档目录已存在: {dest_dir}")

    dest_parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(staged_dir), str(dest_dir))

    tags = [t.strip() for t in (args.tags or "").split(",") if t.strip()]
    now = utc_now_iso()
    initial_status = "pinned" if args.residency in ("pinned", "always_on") else "vaulted"

    reg["skills"][final_id] = {
        "canonical_name": canonical_name,
        "source_type": args.source_type,
        "source_ref": args.source_ref or final_id,
        "origin_skill_id": args.origin or None,
        "status": initial_status,
        "residency": args.residency,
        "residency_reason": (args.residency_reason or "").strip(),
        "mounted_agents": [],
        "category": canonical_category,
        "suite_id": suite_id,
        "tags": tags,
        "description": (args.description or fm["description"]).strip(),
        "routing_hint": routing_hint,
        "conflict_group": conflict_group,
        "role_in_cluster": args.role,
        "superseded_by": args.superseded_by or None,
        "is_meta_skill": bool(args.is_meta or cat_parts[0] == "meta"),
        "vault_path": cp.to_logical_path(dest_dir),
        "upstream_hash": thash,
        "local_hash": thash,
        "installed_at": now,
        "last_updated_at": now,
        "usage_count": 0,
        "last_used_at": None,
    }

    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)
    fission = [a for a in compute_fission_alerts(reg, taxonomy) if a["category"] == canonical_category]

    emit_output(
        {
            "status": "committed",
            "skill_id": final_id,
            "category": canonical_category,
            "suite_id": suite_id,
            "residency": args.residency,
            "vault_path": reg["skills"][final_id]["vault_path"],
            "auto_linked_shared_dirs": shared_links,
            "host_builtin_readonly_notice": (
                f"注意：宿主内置区存在同名原生技能 {host_builtins}（只读保留）；若需挂载置顶请避免无前缀覆盖。"
                if host_builtins
                else None
            ),
            "fission_alerts": fission,
        },
        args.json,
    )


def cmd_abort(cp: ControlPlane, args: argparse.Namespace) -> None:
    target = cp.staging_dir / args.staged_id
    if not target.exists():
        raise FileNotFoundError(f"暂存项不存在: {target}")
    shutil.rmtree(target)
    emit_output({"status": "aborted", "staged_id": args.staged_id}, args.json)


def _role_badge(entry: dict[str, Any]) -> str:
    badges: list[str] = []
    if entry.get("status") == "locally_modified":
        badges.append("已魔改")
    res = entry.get("residency")
    if res == "always_on":
        badges.append("常驻横切")
    elif res == "pinned":
        badges.append("高频置顶")
    role = entry.get("role_in_cluster")
    if role == "primary" and entry.get("conflict_group"):
        badges.append("同簇推荐")
    elif role == "specialized":
        badges.append("特定路线")
    elif role == "deprecated":
        badges.append(f"已弃用->{entry.get('superseded_by') or '?'}")
    if entry.get("is_meta_skill"):
        badges.append("元技能")
    return f"[{'|'.join(badges)}] " if badges else ""


def _active_cluster_routes(reg: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """构建每个冲突/相似簇下的活跃（非归档且非弃用）路线映射，用于强制一句话消歧推荐。"""
    clusters: dict[str, list[dict[str, Any]]] = {}
    for sid, entry in sorted(reg["skills"].items()):
        if entry.get("status") == "archived" or entry.get("role_in_cluster") == "deprecated":
            continue
        grp = entry.get("conflict_group")
        if grp:
            clusters.setdefault(grp, []).append(
                {
                    "skill_id": sid,
                    "role_in_cluster": entry.get("role_in_cluster", "primary"),
                    "recommended": entry.get("role_in_cluster", "primary") == "primary",
                    "routing_hint": entry.get("routing_hint") or entry.get("description", ""),
                    "category": entry.get("category", ""),
                }
            )
    return clusters


def rebuild_derived_views(cp: ControlPlane) -> dict[str, Any]:
    """确定性重建 catalog.json、恒定轻量 Tier 1 INDEX.md（汇聚到二级）与支持三级+展开的 Tier 2 局部视图。"""
    reg = load_registry(cp)
    taxonomy = Taxonomy.load(cp)
    cp.views_dir.mkdir(parents=True, exist_ok=True)

    for old_view in cp.views_dir.glob("*.md"):
        old_view.unlink()

    active_skills = {
        sid: entry for sid, entry in sorted(reg["skills"].items()) if entry.get("status") != "archived"
    }
    clusters = _active_cluster_routes(reg)

    catalog_items: list[dict[str, Any]] = []
    # by_domain[dom][full_subpath] -> list of (sid, entry)
    by_domain: dict[str, dict[str, list[tuple[str, dict[str, Any]]]]] = {}
    # l2_rollup[dom][l2] -> total count under L2 (含 L2 直属与 L3+ 子节点)
    l2_rollup: dict[str, dict[str, int]] = {}
    by_suite: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    resident_items: list[tuple[str, dict[str, Any]]] = []

    for sid, entry in active_skills.items():
        grp = entry.get("conflict_group")
        multi_route = bool(grp and len(clusters.get(grp, [])) >= 2)
        catalog_items.append(
            {
                "id": sid,
                "canonical_name": entry.get("canonical_name", sid),
                "category": entry.get("category", ""),
                "suite_id": entry.get("suite_id"),
                "status": entry.get("status"),
                "residency": entry.get("residency", "on_demand"),
                "tags": entry.get("tags", []),
                "description": entry.get("description", ""),
                "routing_hint": entry.get("routing_hint", ""),
                "conflict_group": grp,
                "role_in_cluster": entry.get("role_in_cluster", "primary"),
                "requires_user_choice": multi_route,
                "superseded_by": entry.get("superseded_by"),
                "is_meta_skill": entry.get("is_meta_skill", False),
                "origin_skill_id": entry.get("origin_skill_id"),
                "vault_path": entry.get("vault_path", ""),
            }
        )
        if entry.get("residency") in ("always_on", "pinned"):
            resident_items.append((sid, entry))

        cat = entry.get("category", "")
        parts = [p for p in cat.split("/") if p]
        if len(parts) >= 2:
            dom, l2 = parts[0], parts[1]
            sub_rest = "/".join(parts[1:])
            by_domain.setdefault(dom, {}).setdefault(sub_rest, []).append((sid, entry))
            l2_rollup.setdefault(dom, {})[l2] = l2_rollup.get(dom, {}).get(l2, 0) + 1

        if entry.get("suite_id"):
            by_suite.setdefault(entry["suite_id"], []).append((sid, entry))

    atomic_write_json(
        cp.catalog_path,
        {"schema_version": "1.2", "generated_at": utc_now_iso(), "total_active": len(catalog_items), "skills": catalog_items},
    )

    # 生成 Tier 2 一级领域局部视图 ledger/views/<domain>.md（完整展示二级与三级+分类及同簇必问提示）
    for dom, sub_map in by_domain.items():
        dom_info = taxonomy.domains.get(dom, {})
        lines = [
            f"# {dom_info.get('title', dom)}（{dom}）局部路由视图",
            "",
            f"> {dom_info.get('summary', '')}",
            "",
        ]
        for sub_rest, items in sorted(sub_map.items()):
            full_cat = f"{dom}/{sub_rest}"
            try:
                cat_title = taxonomy.describe(full_cat)
            except ValueError:
                cat_title = full_cat
            lines.append(f"## {cat_title}（{full_cat}）")
            lines.append("")
            lines.append("| 技能标识 | 角色与描述 | 路由消歧提示（同簇多路线须先请用户选择） |")
            lines.append("| :--- | :--- | :--- |")
            for sid, entry in items:
                badge = _role_badge(entry)
                suite_note = f" *(套件:{entry['suite_id']})*" if entry.get("suite_id") else ""
                grp = entry.get("conflict_group")
                choice_tag = f"**[同簇必问:{grp}]** " if (grp and len(clusters.get(grp, [])) >= 2) else ""
                desc = (entry.get("description") or "").replace("|", "\\|")
                hint = (entry.get("routing_hint") or "唯一匹配直接调用").replace("|", "\\|")
                lines.append(f"| `{sid}`{suite_note} | {badge}{desc} | {choice_tag}{hint} |")
            lines.append("")
        atomic_write_text(cp.views_dir / f"{dom}.md", "\n".join(lines).rstrip() + "\n")

    # 生成 Tier 2 成套技能集局部视图 ledger/views/suite--<suite_id>.md
    for suite_id, suite_meta in sorted(reg["suites"].items()):
        s_items = by_suite.get(suite_id, [])
        disp_eps = suite_meta.get("entrypoints") or infer_suite_entrypoints([sid for sid, _ in s_items])
        lines = [
            f"# 成套技能集视图：{suite_meta.get('title', suite_id)}（suite:{suite_id}）",
            "",
            f"- **套件简介**：{suite_meta.get('description', '')}",
            f"- **默认归类**：`{suite_meta.get('default_category') or '未设置'}`",
            f"- **激活主变体**：`{suite_meta.get('primary_variant', 'default')}`"
            + (
                f"（备查未索引变体：{', '.join(f'`{v}`' for v in suite_meta.get('unindexed_variants', []))}）"
                if suite_meta.get("unindexed_variants")
                else ""
            ),
            f"- **推荐入口技能**：{', '.join(f'`{e}`' for e in disp_eps) or '无特定总入口'}",
            f"- **共享资源目录**：{', '.join(f'`{s}`' for s in suite_meta.get('shared_dirs', [])) or '无'}",
        ]
        if suite_meta.get("canonical_repo_path"):
            lines.append(f"- **伴生运行时根路径**：`{suite_meta['canonical_repo_path']}`")
        lines.append("")
        by_category: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for sid, entry in s_items:
            group = entry.get("category") or "general"
            by_category.setdefault(group, []).append((sid, entry))

        for cat, items in sorted(by_category.items()):
            lines.append(f"## 领域归类分组：{cat}")
            lines.append("")
            lines.append("| 技能标识 | 映射多级领域 | 描述与角色 | 路由消歧提示 |")
            lines.append("| :--- | :--- | :--- | :--- |")
            for sid, entry in items:
                badge = _role_badge(entry)
                desc = (entry.get("description") or "").replace("|", "\\|")
                hint = (entry.get("routing_hint") or "-").replace("|", "\\|")
                lines.append(f"| `{sid}` | `{entry.get('category', '')}` | {badge}{desc} | {hint} |")
            lines.append("")
        atomic_write_text(cp.views_dir / f"suite--{suite_id}.md", "\n".join(lines).rstrip() + "\n")

    # 生成 Tier 1 恒定轻量全局骨架 ledger/INDEX.md（按二级聚合统计，防三级/四级裂变后骨架膨胀）
    idx_lines = [
        "# Skill Butler 全局分类与套件骨架索引",
        "",
        f"- **活跃纳管总数**：{len(active_skills)} 个技能 | {len(reg['suites'])} 个成套技能集 | {len(resident_items)} 个常驻/置顶技能",
        "- **渐进检索规范**：先从下表定位套件或二级类目，再调 `ledger_ops.py browse <路径或suite:id>` 查看三级明细；遇到同簇多活跃路线时必须展示各自 `routing_hint` 并给推荐理由请用户选择。",
        "",
    ]

    if resident_items:
        idx_lines.extend(
            [
                "## 当前全局常驻与置顶技能",
                "",
                "| 技能标识 | 驻留模式 | 所属类目 | 职责简述 |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for sid, entry in resident_items:
            mode_label = "横切常驻 (always_on)" if entry.get("residency") == "always_on" else "高频置顶 (pinned)"
            desc = (entry.get("description") or "")[:60].replace("|", "\\|")
            idx_lines.append(f"| `{sid}` | {mode_label} | `{entry.get('category', '')}` | {desc} |")
        idx_lines.append("")

    if reg["suites"]:
        idx_lines.extend(
            [
                "## 已纳管成套技能集（Suites）",
                "",
                "| 套件标识 | 主变体 | 技能数 | 核心入口技能 | 套件定位 | 局部展开视图 |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for suite_id, smeta in sorted(reg["suites"].items()):
            s_members = by_suite.get(suite_id, [])
            cnt = len(s_members)
            pvar = smeta.get("primary_variant", "default")
            disp_eps = smeta.get("entrypoints") or infer_suite_entrypoints([sid for sid, _ in s_members])
            eps = ", ".join(f"`{e}`" for e in disp_eps) or "-"
            desc = (smeta.get("description") or "").replace("|", "\\|")
            idx_lines.append(
                f"| `suite:{suite_id}` | `{pvar}` | {cnt} | {eps} | {desc} | `ledger/views/suite--{suite_id}.md` |"
            )
        idx_lines.append("")

    idx_lines.extend(
        [
            "## 规范多级功能分类树（二级汇聚骨架）",
            "",
            "| 一级领域 | 二级类目路径（含下辖三级子类汇总） | 技能数 | 职责边界 | 局部展开视图 |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    if l2_rollup:
        for dom in taxonomy.domains:
            if dom not in l2_rollup:
                continue
            dom_info = taxonomy.domains[dom]
            dom_children = _child_map(dom_info)
            for l2, total_cnt in sorted(l2_rollup[dom].items()):
                l2_info = dom_children.get(l2, {})
                summary = (l2_info.get("summary") or "").replace("|", "\\|")
                idx_lines.append(
                    f"| {dom_info.get('title', dom)} (`{dom}`) | `{dom}/{l2}` | {total_cnt} | {summary} | `ledger/views/{dom}.md` |"
                )
    else:
        idx_lines.append("| *(暂无入库技能)* | - | 0 | 执行 `stage` 与 `commit` 入库后自动生成 | - |")

    atomic_write_text(cp.index_path, "\n".join(idx_lines).rstrip() + "\n")
    return {"active_skills": len(active_skills), "suites": len(reg["suites"]), "domains_active": len(l2_rollup)}


def cmd_rebuild(cp: ControlPlane, args: argparse.Namespace) -> None:
    stats = rebuild_derived_views(cp)
    emit_output({"status": "rebuilt", **stats}, args.json)


def cmd_browse(cp: ControlPlane, args: argparse.Namespace) -> None:
    """Tier 2 渐进式浏览：支持按 L1、L1/L2、L1/L2/L3+ 或 suite:<id> 钻取，并自动标注同簇必问路线。"""
    target = (args.target or "").strip().strip("/")
    if not target:
        if not cp.index_path.exists():
            rebuild_derived_views(cp)
        print(cp.index_path.read_text(encoding="utf-8"))
        return

    reg = load_registry(cp)
    clusters = _active_cluster_routes(reg)
    matched: list[dict[str, Any]] = []
    suite_meta_out: dict[str, Any] | None = None

    if target.startswith("suite:"):
        suite_id = target.split(":", 1)[1]
        suite_meta_out = reg["suites"].get(suite_id)
        for sid, entry in sorted(reg["skills"].items()):
            if entry.get("status") != "archived" and entry.get("suite_id") == suite_id:
                grp = entry.get("conflict_group")
                routes = clusters.get(grp, []) if grp else []
                matched.append(
                    {
                        "id": sid,
                        **entry,
                        "skill_md": (cp.resolve_path(entry["vault_path"]) / "SKILL.md").as_posix(),
                        "requires_user_choice": len(routes) >= 2,
                        "cluster_routes": routes if len(routes) >= 2 else [],
                    }
                )
    else:
        for sid, entry in sorted(reg["skills"].items()):
            if entry.get("status") == "archived":
                continue
            cat = entry.get("category", "")
            if cat == target or cat.startswith(f"{target}/"):
                grp = entry.get("conflict_group")
                routes = clusters.get(grp, []) if grp else []
                matched.append(
                    {
                        "id": sid,
                        **entry,
                        "skill_md": (cp.resolve_path(entry["vault_path"]) / "SKILL.md").as_posix(),
                        "requires_user_choice": len(routes) >= 2,
                        "cluster_routes": routes if len(routes) >= 2 else [],
                    }
                )

    if args.json:
        payload: dict[str, Any] = {"target": target, "count": len(matched), "skills": matched}
        if suite_meta_out is not None:
            payload["suite"] = suite_meta_out
        emit_output(payload, True)
        return

    if not matched:
        print(f"未在 '{target}' 下找到活跃技能。")
        return

    print(f"=== 局部展开视图: {target} (共 {len(matched)} 项) ===")
    for item in matched:
        badge = _role_badge(item)
        hint = f" | 消歧提示: {item['routing_hint']}" if item.get("routing_hint") else ""
        choice_warn = (
            f"\n  [同簇多路线必问] 簇 '{item['conflict_group']}' 存在 {len(item['cluster_routes'])} 条活跃路线，请向用户一句话展示各自 routing_hint 并给出推荐理由！"
            if item.get("requires_user_choice")
            else ""
        )
        print(f"- {item['id']} [{item.get('category')}] {badge}{item.get('description', '')}{hint}{choice_warn}")
        print(f"  路径: {item['skill_md']}")


def cmd_search(cp: ControlPlane, args: argparse.Namespace) -> None:
    """跨多维字段加权检索；若命中项所属冲突/相似簇含 >=2 条活跃路线，强制返回 requires_user_choice 与同簇对比清单。"""
    reg = load_registry(cp)
    clusters = _active_cluster_routes(reg)
    q_raw = args.query.strip().lower()
    q_tokens = tokenize_terms(q_raw)

    scored: list[tuple[float, str, dict[str, Any]]] = []
    for sid, entry in reg["skills"].items():
        if entry.get("status") == "archived":
            continue
        if args.category and not entry.get("category", "").startswith(args.category.strip("/")):
            continue
        if args.suite and entry.get("suite_id") != args.suite:
            continue

        score = 0.0
        cname = (entry.get("canonical_name") or sid).lower()
        tags_text = " ".join(entry.get("tags", [])).lower()
        desc_text = (entry.get("description") or "").lower()
        hint_text = (entry.get("routing_hint") or "").lower()
        cat_text = f"{entry.get('category', '')} {entry.get('suite_id') or ''}".lower()

        if q_raw in sid.lower() or q_raw in cname:
            score += 8.0
        if q_raw in tags_text:
            score += 5.0
        if q_raw in desc_text or q_raw in hint_text:
            score += 3.5

        score += 4.0 * len(q_tokens & tokenize_terms(f"{sid} {cname}"))
        score += 3.0 * len(q_tokens & tokenize_terms(tags_text))
        score += 2.0 * len(q_tokens & tokenize_terms(hint_text))
        score += 1.5 * len(q_tokens & tokenize_terms(desc_text))
        score += 1.0 * len(q_tokens & tokenize_terms(cat_text))

        if score <= 0:
            continue

        role = entry.get("role_in_cluster", "primary")
        if role == "primary" and entry.get("conflict_group"):
            score += 1.2
        elif role == "deprecated":
            score = max(0.1, score - 6.0)

        scored.append((round(score, 2), sid, entry))

    scored.sort(key=lambda item: (-item[0], item[1]))
    top_items: list[dict[str, Any]] = []
    for sc, sid, entry in scored[: args.top]:
        grp = entry.get("conflict_group")
        routes = clusters.get(grp, []) if grp else []
        multi = len(routes) >= 2 and entry.get("role_in_cluster") != "deprecated"
        top_items.append(
            {
                "skill_id": sid,
                "score": sc,
                "category": entry.get("category"),
                "suite_id": entry.get("suite_id"),
                "conflict_group": grp,
                "role_in_cluster": entry.get("role_in_cluster", "primary"),
                "requires_user_choice": multi,
                "cluster_routes": routes if multi else [],
                "superseded_by": entry.get("superseded_by"),
                "description": entry.get("description", ""),
                "routing_hint": entry.get("routing_hint", ""),
                "skill_md": f"{cp.resolve_path(entry['vault_path']).as_posix()}/SKILL.md",
            }
        )

    if args.json:
        emit_output({"query": args.query, "results": top_items}, True)
        return

    if not top_items:
        print(f"未检索到与 '{args.query}' 高度匹配的技能；建议直接使用通用能力回答，勿强行套用无关技能。")
        return

    for idx, item in enumerate(top_items, 1):
        dep = f" [已弃用 -> 请改用 {item['superseded_by']}]" if item["role_in_cluster"] == "deprecated" else ""
        hint = f"\n   消歧边界: {item['routing_hint']}" if item["routing_hint"] else ""
        print(f"{idx}. {item['skill_id']} (score={item['score']}, category={item['category']}){dep}")
        print(f"   描述: {item['description']}{hint}")
        if item["requires_user_choice"]:
            routes_str = " ; ".join(
                f"{r['skill_id']}{' [推荐主力]' if r['recommended'] else ''}: {r['routing_hint']}"
                for r in item["cluster_routes"]
            )
            print(f"   [同簇多路线必问] 请先用一句话向用户展示路线并附推荐理由: {routes_str}")
        print(f"   入口: {item['skill_md']}")


def cmd_record_use(cp: ControlPlane, args: argparse.Namespace) -> None:
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    if entry.get("status") == "archived":
        raise ValueError(f"技能 '{args.skill_id}' 当前处于已归档状态，请先 restore 后再使用。")

    entry["usage_count"] = int(entry.get("usage_count", 0)) + 1
    entry["last_used_at"] = utc_now_iso()
    atomic_write_json(cp.registry_path, reg)

    skill_dir = cp.resolve_path(entry["vault_path"])
    skill_md = skill_dir / "SKILL.md"
    suite_id = entry.get("suite_id")
    suite_repo_phys: str | None = None
    suite_shared_phys: list[str] = []
    if suite_id and suite_id in reg["suites"]:
        smeta = reg["suites"][suite_id]
        if smeta.get("canonical_repo_path"):
            rp = cp.resolve_path(smeta["canonical_repo_path"])
            if rp.is_dir():
                suite_repo_phys = rp.as_posix()
        sroot = cp.resolve_path(smeta["vault_root"])
        for sh_name in smeta.get("shared_dirs", []):
            shp = sroot / sh_name
            if shp.is_dir():
                suite_shared_phys.append(shp.as_posix())

    emit_output(
        {
            "skill_id": args.skill_id,
            "usage_count": entry["usage_count"],
            "skill_dir": skill_dir.as_posix(),
            "skill_md_path": skill_md.as_posix(),
            "suite_id": suite_id,
            "suite_shared_dirs": suite_shared_phys,
            "suite_canonical_repo_path": suite_repo_phys,
        },
        args.json,
    )


def cmd_check_drift(cp: ControlPlane, args: argparse.Namespace) -> None:
    """比对 vault/ 磁盘实时哈希与台账 local_hash，捕获绕过管家的手工改动。"""
    reg = load_registry(cp)
    drifted: list[dict[str, str]] = []
    missing: list[str] = []
    checked = 0

    targets = [args.skill_id] if args.skill_id else sorted(reg["skills"].keys())
    for sid in targets:
        if sid not in reg["skills"]:
            raise KeyError(f"未知的 skill_id: {sid}")
        entry = reg["skills"][sid]
        if entry.get("status") == "archived":
            continue
        vpath = cp.resolve_path(entry["vault_path"])
        if not vpath.is_dir():
            missing.append(sid)
            continue
        checked += 1
        live_hash = compute_tree_hash(vpath)
        if live_hash != entry.get("local_hash"):
            drifted.append(
                {
                    "skill_id": sid,
                    "status": entry.get("status", ""),
                    "recorded_hash": entry.get("local_hash", ""),
                    "live_hash": live_hash,
                    "vault_path": str(vpath),
                }
            )

    emit_output(
        {"checked": checked, "drifted_count": len(drifted), "drifted": drifted, "missing": missing},
        args.json,
    )


def cmd_audit(cp: ControlPlane, args: argparse.Namespace) -> None:
    """执行生态健康审计：冷热分层（豁免 always_on）、30+ 分类裂变预警（套件成员豁免）、套件归口偏差提示、宿主内置只读扫描与同簇消歧缺失提醒。"""
    reg = load_registry(cp)
    taxonomy = Taxonomy.load(cp)
    always_on_list: list[str] = []
    pinned_list: list[str] = []
    cold_pinned: list[str] = []
    hot_on_demand: list[str] = []
    clusters: dict[str, list[str]] = {}
    missing_hints_in_cluster: list[str] = []

    for sid, entry in sorted(reg["skills"].items()):
        if entry.get("status") == "archived":
            continue
        res = entry.get("residency", "on_demand")
        uses = int(entry.get("usage_count", 0))

        if res == "always_on":
            always_on_list.append(sid)
        elif res == "pinned":
            pinned_list.append(sid)
            if uses == 0:
                cold_pinned.append(sid)
        else:
            if uses >= cp.hot_promote_threshold:
                hot_on_demand.append(sid)

        grp = entry.get("conflict_group")
        if grp:
            clusters.setdefault(grp, []).append(sid)
            if not (entry.get("routing_hint") or "").strip():
                missing_hints_in_cluster.append(sid)

    fission_alerts = compute_fission_alerts(reg, taxonomy, args.fission_threshold)
    suite_category_deviations: list[dict[str, Any]] = []
    for sid, smeta in sorted(reg["suites"].items()):
        default_cat = smeta.get("default_category")
        active_members = [
            e for e in reg["skills"].values() if e.get("suite_id") == sid and e.get("status") != "archived"
        ]
        member_categories = sorted({e.get("category") for e in active_members if e.get("category")})
        if not default_cat or any(cat != default_cat for cat in member_categories):
            suite_category_deviations.append(
                {
                    "suite_id": sid,
                    "default_category": default_cat,
                    "member_categories": member_categories,
                    "deviating_count": sum(1 for e in active_members if e.get("category") != default_cat),
                    "advice": "如属用户显式二次归类可忽略；如需恢复套件统一归口，可执行 reclassify-suite <suite_id> --category <路径>。",
                }
            )
    builtins = scan_host_builtin_skills(load_agent_targets(cp), cp.protected_entries)

    emit_output(
        {
            "always_on_exempted": always_on_list,
            "pinned_count": len(pinned_list),
            "pinned_over_budget": len(pinned_list) > cp.pinned_budget,
            "cold_pinned_demote_candidates": cold_pinned,
            "hot_on_demand_promote_candidates": hot_on_demand,
            "category_fission_alerts": fission_alerts,
            "suite_category_deviations": suite_category_deviations,
            "conflict_clusters": clusters,
            "cluster_members_missing_routing_hint": missing_hints_in_cluster,
            "host_builtin_readonly_count": len(builtins),
        },
        args.json,
    )


def cmd_archive(cp: ControlPlane, args: argparse.Namespace) -> None:
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    if entry.get("status") == "archived":
        emit_output({"status": "already_archived", "skill_id": args.skill_id}, args.json)
        return

    agent_map = load_agent_targets(cp)
    unmounted: list[str] = []
    for ag_name, ag_dir in agent_map.items():
        link_path = ag_dir / args.skill_id
        if is_dir_link(link_path):
            remove_dir_link(link_path, cp.protected_entries)
            unmounted.append(ag_name)

    src_dir = cp.resolve_path(entry["vault_path"])
    dst_dir = cp.archive_dir / args.skill_id
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    cp.archive_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_dir), str(dst_dir))

    entry["previous_vault_path"] = entry["vault_path"]
    entry["previous_status"] = entry["status"]
    entry["vault_path"] = cp.to_logical_path(dst_dir)
    entry["status"] = "archived"
    entry["residency"] = "on_demand"
    entry["mounted_agents"] = []
    entry["last_updated_at"] = utc_now_iso()

    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)
    emit_output({"status": "archived", "skill_id": args.skill_id, "unmounted_agents": unmounted}, args.json)


def cmd_restore(cp: ControlPlane, args: argparse.Namespace) -> None:
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    if entry.get("status") != "archived":
        raise ValueError(f"技能 '{args.skill_id}' 当前并非归档状态（status={entry.get('status')}）。")

    src_dir = cp.resolve_path(entry["vault_path"])
    prev_logical = entry.get("previous_vault_path")
    if not prev_logical:
        cat_parts = [p for p in entry["category"].split("/") if p]
        restore_dir = cp.vault_dir.joinpath(*cat_parts, args.skill_id)
    else:
        restore_dir = cp.resolve_path(prev_logical)

    restore_dir.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src_dir), str(restore_dir))
    if entry.get("suite_id") and entry["suite_id"] in reg["suites"]:
        smeta = reg["suites"][entry["suite_id"]]
        _ensure_suite_shared_links(cp.resolve_path(smeta["vault_root"]), restore_dir.parent, smeta.get("shared_dirs", []))

    prev_status = entry.pop("previous_status", "vaulted")
    entry.pop("previous_vault_path", None)
    entry["status"] = "locally_modified" if prev_status == "locally_modified" else "vaulted"
    entry["vault_path"] = cp.to_logical_path(restore_dir)
    entry["last_updated_at"] = utc_now_iso()

    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)
    emit_output({"status": "restored", "skill_id": args.skill_id, "vault_path": entry["vault_path"]}, args.json)


def cmd_purge(cp: ControlPlane, args: argparse.Namespace) -> None:
    reg = load_registry(cp)
    if args.skill_id not in reg["skills"]:
        raise KeyError(f"未知的 skill_id: {args.skill_id}")
    entry = reg["skills"][args.skill_id]
    if entry.get("status") != "archived":
        raise ValueError(
            f"高危门禁拦截：技能 '{args.skill_id}' 尚未软删除归档（当前 status={entry.get('status')}），请先执行 archive。"
        )

    mods = load_yaml(cp.modifications_path, default={})
    arch_dir = cp.resolve_path(entry["vault_path"])
    patch_dir = cp.patches_dir / args.skill_id
    has_custom_mod = args.skill_id in mods or patch_dir.exists()

    impact = {
        "skill_id": args.skill_id,
        "affected_paths": [str(p) for p in (arch_dir, patch_dir) if p.exists()],
        "has_local_modifications": has_custom_mod,
        "modification_record": mods.get(args.skill_id),
    }

    if args.dry_run or not args.confirm:
        emit_output(
            {
                "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                "warning": "物理删除不可逆！请核对以下受影响路径与本地魔改留痕，确认无误后附加 --confirm 执行。",
                **impact,
            },
            args.json,
        )
        if not args.dry_run and not args.confirm:
            sys.exit(2)
        return

    if arch_dir.exists():
        shutil.rmtree(arch_dir)
    if patch_dir.exists():
        shutil.rmtree(patch_dir)
    if args.skill_id in mods:
        mods.pop(args.skill_id, None)
        atomic_write_yaml(cp.modifications_path, mods)

    reg["skills"].pop(args.skill_id, None)
    atomic_write_json(cp.registry_path, reg)
    emit_output({"status": "purged", **impact}, args.json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Skill Butler 权威台账、动态多级分类裂变与套件主变体治理引擎")
    parser.add_argument("--root", help="控制面根目录（默认读取 SKILL_BUTLER_HOME 或 ~/.skill-butler）")
    parser.add_argument("--json", action="store_true", help="以标准 JSON 格式输出结果")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="初始化控制面目录结构与默认三级分类体系")

    p_addcat = sub.add_parser("add-category", help="动态注册第三级（或裂变后的更深层级）规范分类子类")
    p_addcat.add_argument("category_path", help="新分类路径，如 'engineering/ai-systems/mcp-servers'")
    p_addcat.add_argument("--title", required=True, help="新子类中文标题")
    p_addcat.add_argument("--summary", required=True, help="新子类职责边界说明")

    p_recls = sub.add_parser("reclassify", help="重归类或向裂变出的下级子类迁移技能（自动重连挂载软链）")
    p_recls.add_argument("skill_id")
    p_recls.add_argument("--category", required=True, help="目标多级分类路径")
    p_recls.add_argument("--dry-run", action="store_true")

    p_recls_suite = sub.add_parser("reclassify-suite", help="按套件批量统一归类并更新套件默认归类（物理目录内聚不变）")
    p_recls_suite.add_argument("suite_id")
    p_recls_suite.add_argument("--category", required=True, help="套件统一的目标多级分类路径")
    p_recls_suite.add_argument("--dry-run", action="store_true")

    p_insp = sub.add_parser("inspect-source", help="只读探测候选源，识别单技能、成套集合（Suite）与多宿主平行变体")
    p_insp.add_argument("source_path", help="待探测的本地技能目录或仓库路径")
    p_insp.add_argument("--source-ref", default="", help="可选上游来源标识")

    p_suite = sub.add_parser("register-suite", help="手工注册成套技能集（Skill Suite）并导入共享目录")
    p_suite.add_argument("suite_id")
    p_suite.add_argument("--title", default="")
    p_suite.add_argument("--description", required=True)
    p_suite.add_argument("--source-type", default="external_git", choices=["external_git", "local_authored", "local_fork"])
    p_suite.add_argument("--source-ref", default="")
    p_suite.add_argument("--shared-dir", action="append")
    p_suite.add_argument("--entrypoints", default="")
    p_suite.add_argument("--category", default="", help="套件默认规范分类路径（可选；未传时继承既有值或成员统一分类）")

    p_imps = sub.add_parser("import-suite", help="带主变体筛选器（Suite Variant Filter）的一键套件导入")
    p_imps.add_argument("source_path", help="多技能仓库根目录")
    p_imps.add_argument("--suite", required=True, help="套件唯一标识")
    p_imps.add_argument("--title", default="")
    p_imps.add_argument("--description", required=True)
    p_imps.add_argument("--variant", default="", help="当存在多宿主平行目录时，指定唯一激活入检索索引的主变体（如 skills）")
    p_imps.add_argument("--agent-variant", action="append", help="可选按宿主绑定特定变体（如 codex=skills-codex）")
    p_imps.add_argument("--default-category", required=True, help="套件成员默认映射的规范多级分类")
    p_imps.add_argument("--category-map", default="", help="可选 JSON 映射文件（按技能名精细指定多级分类；仅用户明确要求套件二次归类时使用，默认不推荐）")
    p_imps.add_argument("--shared-dir", action="append", help="额外共享目录路径")
    p_imps.add_argument("--entrypoints", default="")
    p_imps.add_argument("--source-ref", default="")
    p_imps.add_argument("--dry-run", action="store_true")

    p_stage = sub.add_parser("stage", help="将候选单技能拷入 staging/ 隔离沙箱并执行冲突预检")
    p_stage.add_argument("source_path")
    p_stage.add_argument("--id")
    p_stage.add_argument("--source-ref", default="")

    p_commit = sub.add_parser("commit", help="校验多级分类（L2/L3+）与消歧规则，原子归类入库")
    p_commit.add_argument("staged_id")
    p_commit.add_argument("--id")
    p_commit.add_argument("--category", required=True, help="规范多级分类路径 '<L1>/<L2>[/<L3>...]'")
    p_commit.add_argument("--suite")
    p_commit.add_argument("--tags", default="")
    p_commit.add_argument("--description", default="")
    p_commit.add_argument("--source-type", default="external_git", choices=["external_git", "local_authored", "local_fork"])
    p_commit.add_argument("--source-ref", default="")
    p_commit.add_argument("--origin", default="", help="派生自哪个上游原技能 ID（血缘追溯）")
    p_commit.add_argument("--residency", default="on_demand", choices=["on_demand", "pinned", "always_on"])
    p_commit.add_argument("--residency-reason", default="")
    p_commit.add_argument("--routing-hint", default="")
    p_commit.add_argument("--conflict-group", default="")
    p_commit.add_argument("--role", default="primary", choices=["primary", "specialized", "deprecated"])
    p_commit.add_argument("--superseded-by", default="")
    p_commit.add_argument("--is-meta", action="store_true")
    p_commit.add_argument("--allow-duplicate", action="store_true")

    p_abort = sub.add_parser("abort", help="取消并清理 staging/ 下的暂存项")
    p_abort.add_argument("staged_id")

    sub.add_parser("rebuild", help="无损重建 catalog.json、INDEX.md 与 ledger/views/*.md")

    p_browse = sub.add_parser("browse", help="分级浏览 Tier 1 骨架或 Tier 2 指定多级类目/套件清单")
    p_browse.add_argument("target", nargs="?", default="")

    p_search = sub.add_parser("search", help="多维加权检索技能候选（自动标注同簇多路线必问提示）")
    p_search.add_argument("query")
    p_search.add_argument("--category", default="")
    p_search.add_argument("--suite", default="")
    p_search.add_argument("--top", type=int, default=5)

    p_use = sub.add_parser("record-use", help="记录技能命中调用并输出 SKILL.md 路径")
    p_use.add_argument("skill_id")

    p_drift = sub.add_parser("check-drift", help="检测 vault/ 内文件是否发生手工修改哈希漂移")
    p_drift.add_argument("skill_id", nargs="?", default="")

    p_audit = sub.add_parser("audit", help="输出双轨常驻冷热分层、30+ 分类裂变与相似簇健康审计报告")
    p_audit.add_argument("--fission-threshold", type=int, default=None, help="覆盖分类裂变告警阈值（默认 30）")

    p_arch = sub.add_parser("archive", help="软删除停用技能至 archive/")
    p_arch.add_argument("skill_id")

    p_rest = sub.add_parser("restore", help="从 archive/ 恢复技能")
    p_rest.add_argument("skill_id")

    p_purge = sub.add_parser("purge", help="物理删除已归档技能（强制 --dry-run 预览与 --confirm 门禁）")
    p_purge.add_argument("skill_id")
    p_purge.add_argument("--dry-run", action="store_true")
    p_purge.add_argument("--confirm", action="store_true")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args(normalize_cli_global_flags(sys.argv[1:]))
    cp = ControlPlane(args.root)

    dispatch = {
        "init": cmd_init,
        "add-category": cmd_add_category,
        "reclassify": cmd_reclassify,
        "reclassify-suite": cmd_reclassify_suite,
        "inspect-source": cmd_inspect_source,
        "register-suite": cmd_register_suite,
        "import-suite": cmd_import_suite,
        "stage": cmd_stage,
        "commit": cmd_commit,
        "abort": cmd_abort,
        "rebuild": cmd_rebuild,
        "browse": cmd_browse,
        "search": cmd_search,
        "record-use": cmd_record_use,
        "check-drift": cmd_check_drift,
        "audit": cmd_audit,
        "archive": cmd_archive,
        "restore": cmd_restore,
        "purge": cmd_purge,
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
