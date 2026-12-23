#!/usr/bin/env python3
"""Skill Butler 存量扁平技能识别、仓库溯源、关联聚类与“扁平化 <-> 组织化”双向无损转换引擎。"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import shutil
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from core import (
    HASH_IGNORED_NAMES,
    PROTECTED_AGENT_ENTRIES,
    ControlPlane,
    Taxonomy,
    _child_map,
    atomic_write_json,
    bundled_repo_root,
    compute_tree_hash,
    create_dir_link,
    emit_output,
    is_dir_link,
    load_json,
    parse_skill_frontmatter,
    read_link_target,
    remove_dir_link,
    tokenize_terms,
    utc_now_iso,
)
from ledger_ops import (
    _ensure_suite_shared_links,
    copy_clean_skill_tree,
    detect_suite_variants,
    empty_registry,
    load_registry,
    rebuild_derived_views,
)
from mount_mgr import (
    BUTLER_ENTRY_NAME,
    _sync_agent_links,
    load_agents_state,
    select_agents,
)

GENERIC_STEM_NOISE = frozenset({"skill", "skills", "agent", "agents", "claude", "codex", "cursor", "tool", "tools", "ai"})


def _build_repo_url_regex(repo_hosts: tuple[str, ...]) -> re.Pattern[str]:
    escaped_hosts = "|".join(re.escape(h.strip()) for h in repo_hosts if h.strip())
    return re.compile(rf"https?://({escaped_hosts})/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


def _clean_repo_url(owner: str, repo: str, host: str = "github.com") -> tuple[str, str]:
    clean_repo = repo.rstrip(".)],\"'/")
    if clean_repo.endswith(".git"):
        clean_repo = clean_repo[:-4]
    return f"https://{host}/{owner}/{clean_repo}", clean_repo


def read_git_origin_url(repo_dir: Path) -> str | None:
    """纯只读解析 .git/config 提取远程 origin 仓库地址（零子进程开销，兼容 worktree gitdir 指向）。"""
    git_entry = repo_dir / ".git"
    if not git_entry.exists():
        return None

    git_dir = git_entry
    if git_entry.is_file():
        txt = git_entry.read_text(encoding="utf-8", errors="replace").strip()
        if txt.startswith("gitdir:"):
            rel = txt.split(":", 1)[1].strip()
            git_dir = (repo_dir / rel).resolve()

    cfg_file = git_dir / "config"
    if not cfg_file.is_file():
        return None

    parser = configparser.ConfigParser(strict=False)
    try:
        cleaned_lines = [ln.lstrip() for ln in cfg_file.read_text(encoding="utf-8", errors="replace").splitlines()]
        parser.read_string("\n".join(cleaned_lines))
        for sec in ('remote "origin"', 'remote "upstream"'):
            if parser.has_section(sec) and parser.has_option(sec, "url"):
                return parser.get(sec, "url").strip()
    except Exception:
        pass
    return None


def find_enclosing_git_origin(path: Path, stop_at: Path) -> tuple[str | None, Path | None]:
    """沿真实解析路径向上查找最近的 .git 仓库（用于识别指向本地克隆仓子目录的 Junction/Symlink 技能）。"""
    curr = path.resolve()
    stop_resolved = stop_at.resolve()
    for candidate in [curr, *curr.parents]:
        if candidate == stop_resolved or candidate == candidate.parent:
            break
        url = read_git_origin_url(candidate)
        if url:
            return url, candidate
    return None, None


def extract_self_repo_clues(
    skill_dir: Path,
    canonical_name: str,
    repo_hosts: tuple[str, ...] = ("github.com", "gitlab.com", "gitee.com"),
) -> dict[str, Any]:
    """从锁文件、溯源清单、README 与 SKILL.md 中打分提取技能自身的公开仓库链接（支持配置扩展托管域名并过滤无关依赖链接）。"""
    scored_urls: dict[str, tuple[int, str]] = {}
    referenced_urls: set[str] = set()
    sibling_shared_refs: set[str] = set()
    has_codex_scaffold = (skill_dir / "agents" / "openai.yaml").is_file()
    url_pattern = _build_repo_url_regex(repo_hosts)

    folder_lower = skill_dir.name.lower()
    cname_lower = canonical_name.lower()
    skill_stems = {t for t in re.split(r"[-_]+", f"{folder_lower}-{cname_lower}") if len(t) >= 3 and t not in GENERIC_STEM_NOISE}

    for fp in sorted(skill_dir.rglob("*")):
        if not fp.is_file() or any(p in HASH_IGNORED_NAMES for p in fp.parts):
            continue
        if fp.suffix.lower() not in (".md", ".json", ".yaml", ".yml", ".toml", ".lock", ".txt"):
            continue
        # 跳过超大型静态文件以保证扫描极速完成
        if fp.stat().st_size > 256_000:
            continue

        fname_low = fp.name.lower()
        is_meta_manifest = (
            "provenance" in fname_low
            or "lock" in fname_low
            or fname_low in ("package.json", "plugin.json", "marketplace.json", "manifest.json")
        )
        text = fp.read_text(encoding="utf-8", errors="replace")

        # 检测对同级共享目录的相对路径依赖（如 ../shared-references/...）
        for m_rel in re.findall(r"\.\./([A-Za-z0-9_.-]+(?:references|shared|common|assets)[A-Za-z0-9_.-]*)/", text):
            sibling_shared_refs.add(m_rel)

        for line in text.splitlines():
            for match in url_pattern.finditer(line):
                host, owner, raw_repo = match.group(1), match.group(2), match.group(3)
                norm_url, repo_clean = _clean_repo_url(owner, raw_repo, host)
                referenced_urls.add(norm_url)

                score = 0
                evidence = f"file:{fp.relative_to(skill_dir).as_posix()}"
                repo_low = repo_clean.lower()
                repo_stems = {t for t in re.split(r"[-_]+", repo_low) if len(t) >= 3 and t not in GENERIC_STEM_NOISE}

                if is_meta_manifest:
                    score += 10
                    evidence = f"manifest:{fp.name}"
                if repo_low in (folder_lower, cname_lower):
                    score += 9
                    evidence = f"exact_repo_name_match:{fp.name}"
                elif skill_stems and (skill_stems <= repo_stems or len(skill_stems & repo_stems) >= 2):
                    score += 6
                    evidence = f"stem_repo_match:{fp.name}"

                line_low = line.lower()
                if any(kw in line_low for kw in ("git clone", "npx skills", "repository", "homepage", "source:", "repo:")):
                    score += 4

                prev_score = scored_urls.get(norm_url, (-1, ""))[0]
                if score > prev_score:
                    scored_urls[norm_url] = (score, evidence)

    best_url = None
    best_score = 0
    best_evidence = ""
    for url, (sc, ev) in sorted(scored_urls.items(), key=lambda x: (-x[1][0], x[0])):
        if sc >= 6:
            best_url, best_score, best_evidence = url, sc, ev
            break

    return {
        "inferred_repo_url": best_url,
        "confidence": "high" if best_score >= 9 else ("medium" if best_score >= 6 else "none"),
        "evidence": best_evidence,
        "referenced_external_urls": sorted(referenced_urls - ({best_url} if best_url else set()))[:5],
        "sibling_shared_refs": sorted(sibling_shared_refs),
        "has_codex_scaffold": has_codex_scaffold,
    }


def probe_github_remote_candidate(skill_name: str) -> str | None:
    """可选在线检索钩子（仅在显式开启 --probe-remote 时调用）：通过 GitHub 公开搜索 API 查找同名 Skill 仓库候选。"""
    q = urllib.parse.quote(f"{skill_name} in:name")
    api_url = f"https://api.github.com/search/repositories?q={q}&per_page=3"
    req = urllib.request.Request(api_url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Skill-Butler/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for item in data.get("items", []):
                if str(item.get("name", "")).lower() == skill_name.lower():
                    return item.get("html_url")
    except Exception:
        return None
    return None


def suggest_taxonomy_category(taxonomy: Taxonomy, name: str, description: str) -> str:
    """基于 taxonomy.yaml 全节点语义词元重合度，以零硬编码方式为任意存量技能推荐最贴切的规范多级分类。"""
    skill_tokens = tokenize_terms(f"{name} {description}")
    best_path = "engineering/quality-testing"
    best_score = -1.0

    def _walk(curr_map: dict[str, Any], prefix: list[str]) -> None:
        nonlocal best_path, best_score
        for key, node in curr_map.items():
            path_parts = [*prefix, key]
            children = _child_map(node)
            if len(path_parts) >= 2:
                node_text = f"{' '.join(path_parts)} {node.get('title', '')} {node.get('summary', '')}"
                ntoks = tokenize_terms(node_text)
                overlap = len(skill_tokens & ntoks)
                # 鼓励匹配到语义更具体的第三级节点（微幅深度奖励）
                depth_bonus = 0.25 if len(path_parts) >= 3 and overlap > 0 else 0.0
                score = overlap + depth_bonus
                if score > best_score:
                    best_score = score
                    best_path = "/".join(path_parts)
            if children:
                _walk(children, path_parts)

    _walk(taxonomy.domains, [])
    return best_path


def discover_host_inventory(cp: ControlPlane, agent_csv: str | None = None, probe_remote: bool = False) -> dict[str, Any]:
    """全量只读扫描本机受管 Agent 目录：区分宿主原生技能、第三方公开仓库技能与本机自研技能，并聚类同源套件与关联家族。"""
    targets_all, _, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, agent_csv)
    taxonomy = Taxonomy.load(cp)

    host_builtins: list[dict[str, str]] = []
    butler_mounted: list[dict[str, str]] = []
    nested_suite_repos: list[dict[str, Any]] = []
    shared_asset_dirs: list[dict[str, str]] = []
    flat_skills: list[dict[str, Any]] = []

    # 建立本地已存在的整仓克隆子技能指纹库（用于把散落平铺出来的单技能精准溯源回其原公开仓库）
    monorepo_subskill_index: dict[str, dict[str, Any]] = {}

    # 第一遍：收集宿主只读原生技能、已挂载控制面链接、以及混在扫描目录里的整仓克隆多技能源
    for ag_name, ag_dir in targets.items():
        parent_builtin = ag_dir.parent / "builtin" / "skills"
        if parent_builtin.is_dir():
            for sm in sorted(parent_builtin.rglob("SKILL.md")):
                fm = parse_skill_frontmatter(sm)
                host_builtins.append(
                    {
                        "agent": ag_name,
                        "name": fm["name"],
                        "location_type": "parent_builtin",
                        "path": str(sm.parent),
                        "policy": "readonly_preserve",
                    }
                )

        if not ag_dir.is_dir():
            continue

        for entry in sorted(ag_dir.iterdir(), key=lambda p: p.name.lower()):
            if entry.name in PROTECTED_AGENT_ENTRIES:
                for sm in sorted(entry.rglob("SKILL.md")):
                    fm = parse_skill_frontmatter(sm)
                    host_builtins.append(
                        {
                            "agent": ag_name,
                            "name": fm["name"],
                            "location_type": f"agent_{entry.name}",
                            "path": str(sm.parent),
                            "policy": "readonly_preserve",
                        }
                    )
                continue

            if not entry.is_dir() and not is_dir_link(entry):
                continue

            if is_dir_link(entry):
                tgt = read_link_target(entry)
                try:
                    tgt.relative_to(cp.root)
                    butler_mounted.append({"agent": ag_name, "name": entry.name, "target": str(tgt)})
                    continue
                except ValueError:
                    pass

            if not (entry / "SKILL.md").is_file():
                # 顶层无 SKILL.md：检查是否为整仓克隆的多技能仓库，或是 shared-references 共享资源目录
                sub_mds = [p for p in entry.rglob("SKILL.md") if not any(x in HASH_IGNORED_NAMES for x in p.parts)]
                if sub_mds:
                    git_url = read_git_origin_url(entry)
                    vinfo = detect_suite_variants(entry)
                    primary_var = vinfo["recommended_primary_variant"]
                    sample_descs = " ".join(
                        it["description"] for it in vinfo["variant_buckets"].get(primary_var or "", [])[:8]
                    )
                    nested_suite_repos.append(
                        {
                            "agent": ag_name,
                            "folder_name": entry.name,
                            "path": str(entry),
                            "repo_url": git_url,
                            "has_parallel_variants": vinfo["has_parallel_variants"],
                            "recommended_primary_variant": primary_var,
                            "variants": {k: len(v) for k, v in vinfo["variant_buckets"].items()},
                            "suggested_category": suggest_taxonomy_category(taxonomy, entry.name, sample_descs),
                        }
                    )
                    if primary_var and primary_var in vinfo["variant_buckets"]:
                        for sub_it in vinfo["variant_buckets"][primary_var]:
                            sub_dir = entry / sub_it["relative_dir"]
                            monorepo_subskill_index[sub_it["folder_name"]] = {
                                "monorepo_folder": entry.name,
                                "monorepo_path": str(entry),
                                "repo_url": git_url,
                                "relative_dir": sub_it["relative_dir"],
                                "tree_hash": compute_tree_hash(sub_dir),
                            }
                            monorepo_subskill_index[sub_it["name"]] = monorepo_subskill_index[sub_it["folder_name"]]
                else:
                    shared_asset_dirs.append({"agent": ag_name, "folder_name": entry.name, "path": str(entry)})

    # 第二遍：扫描所有平铺单技能，执行多维仓库溯源与第三方/自研分类
    for ag_name, ag_dir in targets.items():
        if not ag_dir.is_dir():
            continue
        for entry in sorted(ag_dir.iterdir(), key=lambda p: p.name.lower()):
            if entry.name in PROTECTED_AGENT_ENTRIES:
                continue
            if is_dir_link(entry):
                tgt = read_link_target(entry)
                try:
                    tgt.relative_to(cp.root)
                    continue
                except ValueError:
                    pass
            if not (entry / "SKILL.md").is_file():
                continue

            fm = parse_skill_frontmatter(entry / "SKILL.md")
            cname = fm["name"]
            thash = compute_tree_hash(entry)
            link_mode = "junction_or_symlink" if is_dir_link(entry) else "plain_dir"

            repo_url: str | None = read_git_origin_url(entry)
            provenance_source = "direct_git_origin" if repo_url else ""
            confidence = "high" if repo_url else "none"
            parent_monorepo: str | None = None
            drifted_from_monorepo = False

            if not repo_url and is_dir_link(entry):
                enc_url, enc_repo = find_enclosing_git_origin(read_link_target(entry), ag_dir.parent)
                if enc_url:
                    repo_url = enc_url
                    parent_monorepo = enc_repo.name if enc_repo else None
                    provenance_source = f"link_target_git_repo:{parent_monorepo}"
                    confidence = "high"

            if not repo_url and (entry.name in monorepo_subskill_index or cname in monorepo_subskill_index):
                m_hit = monorepo_subskill_index.get(entry.name) or monorepo_subskill_index[cname]
                repo_url = m_hit["repo_url"] or m_hit["monorepo_folder"]
                parent_monorepo = m_hit["monorepo_folder"]
                drifted_from_monorepo = thash != m_hit["tree_hash"]
                provenance_source = f"matched_local_monorepo:{parent_monorepo}@{m_hit['relative_dir']}"
                confidence = "high"

            clues = extract_self_repo_clues(entry, cname, cp.repo_hosts)
            if not repo_url and clues["inferred_repo_url"]:
                repo_url = clues["inferred_repo_url"]
                provenance_source = clues["evidence"]
                confidence = clues["confidence"]

            if not repo_url and probe_remote and not clues["has_codex_scaffold"]:
                remote_cand = probe_github_remote_candidate(cname)
                if remote_cand:
                    repo_url = remote_cand
                    provenance_source = "github_remote_name_search"
                    confidence = "candidate_remote"

            if repo_url or clues["sibling_shared_refs"]:
                origin_kind = "third_party"
            elif clues["has_codex_scaffold"]:
                origin_kind = "local_authored"
            else:
                origin_kind = "third_party_or_local_untracked"

            flat_skills.append(
                {
                    "agent": ag_name,
                    "folder_name": entry.name,
                    "canonical_name": cname,
                    "path": str(entry),
                    "physical_mode": link_mode,
                    "tree_hash": thash,
                    "origin_kind": origin_kind,
                    "repo_url": repo_url,
                    "repo_confidence": confidence,
                    "provenance_evidence": provenance_source,
                    "matched_monorepo": parent_monorepo,
                    "drifted_from_monorepo": drifted_from_monorepo,
                    "sibling_shared_refs": clues["sibling_shared_refs"],
                    "has_codex_scaffold": clues["has_codex_scaffold"],
                    "ctime_bucket": int(entry.stat().st_ctime) // 3600,
                    "description": fm["description"][:160],
                    "suggested_category": suggest_taxonomy_category(taxonomy, cname, fm["description"]),
                }
            )

    # 第三遍：四维关联图分析（同源公开仓库簇、共享底层目录簇、跨技能互引工作流家族、跨 Agent 重复拷贝）
    by_repo_clusters: dict[str, list[dict[str, str]]] = {}
    by_shared_asset_clusters: dict[str, list[str]] = {}
    by_name_across_agents: dict[str, list[dict[str, str]]] = {}

    all_cnames = {item["canonical_name"] for item in flat_skills}
    cross_mentions: dict[str, list[str]] = {}

    for item in flat_skills:
        ident = f"{item['agent']}:{item['folder_name']}"
        if item["repo_url"]:
            by_repo_clusters.setdefault(item["repo_url"], []).append(
                {"ident": ident, "canonical_name": item["canonical_name"]}
            )
        for sref in item["sibling_shared_refs"]:
            by_shared_asset_clusters.setdefault(sref, []).append(ident)
        by_name_across_agents.setdefault(item["canonical_name"], []).append(
            {"agent": item["agent"], "path": item["path"], "tree_hash": item["tree_hash"]}
        )

        # 扫描正文对本机其他已安装平铺技能的显式编排或互斥边界互指
        s_path = Path(item["path"]) / "SKILL.md"
        txt = s_path.read_text(encoding="utf-8", errors="replace")
        mentioned = sorted(
            other
            for other in all_cnames
            if other != item["canonical_name"]
            and len(other) >= 6
            and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(other)}(?![A-Za-z0-9_-])", txt)
        )
        if mentioned:
            cross_mentions[ident] = mentioned

    # 仅当同一公开仓库包含 >= 2 个不同 canonical_name 的技能时，才判定为同源多技能套件簇（避免将跨 Agent 重复拷贝的单技能误判为套件）
    co_repo_suites = []
    for r_url, members in sorted(by_repo_clusters.items(), key=lambda x: -len(x[1])):
        distinct_names = sorted({m["canonical_name"] for m in members})
        if len(distinct_names) >= 2:
            co_repo_suites.append(
                {
                    "repo_url": r_url,
                    "recommended_suite_id": re.sub(
                        r"[^a-z0-9_-]+", "-", r_url.rstrip("/").removesuffix(".git").split("/")[-1].lower()
                    ).strip("-"),
                    "distinct_skill_count": len(distinct_names),
                    "flattened_member_count": len(members),
                    "sample_members": [m["ident"] for m in members[:12]],
                    "advice": "这批平铺技能原本同属一个公开多技能仓库，强烈建议收敛为 suites/<suite-id> 自成一类纳管！",
                }
            )

    cross_agent_duplicates: list[dict[str, Any]] = []
    for cname, locs in sorted(by_name_across_agents.items()):
        if len(locs) >= 2:
            hashes = {x["tree_hash"] for x in locs}
            cross_agent_duplicates.append(
                {
                    "canonical_name": cname,
                    "identical_content": len(hashes) == 1,
                    "locations": locs,
                }
            )

    # 通过无向连通分量提取跨技能互指的关联家族（排除已在大型同源公开仓库簇内的节点，突出自研/散装关联组）
    co_repo_member_names = {
        m["ident"].split(":", 1)[1] for c in co_repo_suites for m in by_repo_clusters.get(c["repo_url"], [])
    }
    adj: dict[str, set[str]] = {}
    for src_ident, targets_list in cross_mentions.items():
        s_name = src_ident.split(":", 1)[1]
        if s_name in co_repo_member_names:
            continue
        for t_name in targets_list:
            if t_name in co_repo_member_names:
                continue
            adj.setdefault(s_name, set()).add(t_name)
            adj.setdefault(t_name, set()).add(s_name)

    visited: set[str] = set()
    related_families: list[list[str]] = []
    for node in sorted(adj.keys()):
        if node in visited:
            continue
        comp: list[str] = []
        queue = [node]
        visited.add(node)
        while queue:
            cur = queue.pop(0)
            comp.append(cur)
            for nxt in sorted(adj.get(cur, [])):
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append(nxt)
        if len(comp) >= 2:
            related_families.append(sorted(comp))

    # 自动识别自带废弃声明（DEPRECATED / superseded by）的存量技能，以及跨来源高相似度候选簇
    deprecated_candidates: list[dict[str, str | None]] = []
    unique_by_name: dict[str, dict[str, Any]] = {}
    for item in flat_skills:
        unique_by_name.setdefault(item["canonical_name"], item)
        desc = item["description"]
        if re.search(r"\bDEPRECATED\b|已弃用|已废弃|superseded by", desc, re.IGNORECASE):
            m_sup = re.search(r"superseded by\s+[/`$]?([a-z0-9][a-z0-9_-]*)", desc, re.IGNORECASE)
            deprecated_candidates.append(
                {
                    "canonical_name": item["canonical_name"],
                    "superseded_by": m_sup.group(1) if m_sup else None,
                    "description": desc,
                }
            )

    sim_adj: dict[str, set[str]] = {}
    u_names = sorted(unique_by_name.keys())
    u_tokens = {
        n: tokenize_terms(f"{n} {unique_by_name[n]['description']}") - GENERIC_STEM_NOISE for n in u_names
    }
    for i in range(len(u_names)):
        for j in range(i + 1, len(u_names)):
            a, b = u_names[i], u_names[j]
            ta, tb = u_tokens[a], u_tokens[b]
            # 若不在同一个公开仓库内，但词干或功能高度重合，归入跨源相似候选簇供对齐 routing_hint
            same_repo = bool(unique_by_name[a]["repo_url"] and unique_by_name[a]["repo_url"] == unique_by_name[b]["repo_url"])
            if same_repo or not ta or not tb:
                continue
            jacc = len(ta & tb) / len(ta | tb)
            a_stems = set(a.split("-")) - GENERIC_STEM_NOISE
            b_stems = set(b.split("-")) - GENERIC_STEM_NOISE
            if jacc >= cp.similarity_warn_threshold or (a_stems and b_stems and len(a_stems & b_stems) >= 2):
                sim_adj.setdefault(a, set()).add(b)
                sim_adj.setdefault(b, set()).add(a)

    sim_visited: set[str] = set()
    similarity_clusters: list[list[str]] = []
    for n in sorted(sim_adj.keys()):
        if n in sim_visited:
            continue
        grp: list[str] = []
        q = [n]
        sim_visited.add(n)
        while q:
            cur = q.pop(0)
            grp.append(cur)
            for nxt in sorted(sim_adj.get(cur, [])):
                if nxt not in sim_visited:
                    sim_visited.add(nxt)
                    q.append(nxt)
        if len(grp) >= 2:
            similarity_clusters.append(sorted(grp))

    return {
        "scanned_agents": {k: str(v) for k, v in targets.items()},
        "summary": {
            "host_builtin_readonly_count": len(host_builtins),
            "butler_already_mounted_count": len(butler_mounted),
            "flat_skills_total": len(flat_skills),
            "third_party_with_repo_url": sum(1 for x in flat_skills if x["repo_url"]),
            "local_authored_count": sum(1 for x in flat_skills if x["origin_kind"] == "local_authored"),
            "untracked_need_review_count": sum(
                1 for x in flat_skills if x["origin_kind"] == "third_party_or_local_untracked"
            ),
            "nested_cloned_suite_repos_count": len(nested_suite_repos),
            "co_repo_flattened_clusters_count": len(co_repo_suites),
            "cross_agent_duplicates_count": len(cross_agent_duplicates),
            "deprecated_candidates_count": len(deprecated_candidates),
            "cross_source_similarity_clusters_count": len(similarity_clusters),
        },
        "host_builtins_readonly": host_builtins,
        "butler_mounted": butler_mounted,
        "nested_suite_repos": nested_suite_repos,
        "shared_asset_dirs": shared_asset_dirs,
        "co_repo_suite_clusters": co_repo_suites,
        "shared_asset_dependency_clusters": by_shared_asset_clusters,
        "related_skill_families": related_families,
        "cross_source_similarity_clusters": similarity_clusters,
        "deprecated_candidates": deprecated_candidates,
        "cross_skill_reference_edges": cross_mentions,
        "cross_agent_duplicates": cross_agent_duplicates,
        "flat_skills": flat_skills,
    }


def build_migration_plan(cp: ControlPlane, inv: dict[str, Any]) -> dict[str, Any]:
    """根据只读探测清单自动生成可人工审阅编辑的“扁平化 -> 组织化”无损转换蓝图（JSON）。"""
    # 建立同源公开仓映射：若多个平铺技能同属一个仓库，自动聚合成 suite_group
    co_repo_map: dict[str, str] = {
        c["repo_url"]: c["recommended_suite_id"] for c in inv["co_repo_suite_clusters"]
    }
    nested_by_url: dict[str, dict[str, Any]] = {
        r["repo_url"]: r for r in inv["nested_suite_repos"] if r.get("repo_url")
    }

    suites_plan: dict[str, dict[str, Any]] = {}
    standalone_plan: dict[str, dict[str, Any]] = {}
    dedup_redundant_flat_paths: list[dict[str, str]] = []

    # 纳入扫描目录中尚未平铺展开但整仓克隆的多技能套件仓库（分类完全基于 taxonomy.yaml 动态语义匹配，零硬编码过拟合）
    taxonomy = Taxonomy.load(cp)
    for nrepo in inv["nested_suite_repos"]:
        r_url = nrepo.get("repo_url") or nrepo["folder_name"]
        sid = co_repo_map.get(r_url) or re.sub(r"[^a-z0-9_-]+", "-", nrepo["folder_name"].lower()).strip("-")
        suites_plan[sid] = {
            "suite_id": sid,
            "title": nrepo["folder_name"],
            "repo_url": nrepo.get("repo_url"),
            "monorepo_source_path": nrepo["path"],
            "primary_variant": nrepo.get("recommended_primary_variant") or "skills",
            "has_parallel_variants": nrepo.get("has_parallel_variants", False),
            "default_category": nrepo.get("suggested_category") or suggest_taxonomy_category(taxonomy, sid, ""),
            "flattened_dirs_to_absorb": [],
            "shared_dirs_to_absorb": [],
        }

    # 挂载同级共享目录（如 ~/.agents/skills/shared-references）到引用它的套件中
    shared_lookup = {s["folder_name"]: s["path"] for s in inv["shared_asset_dirs"]}

    for item in inv["flat_skills"]:
        cname = item["canonical_name"]
        r_url = item.get("repo_url")

        # 若该平铺技能属于某个多成员同源公开仓库簇，归入对应套件收敛计划
        if r_url and r_url in co_repo_map:
            sid = co_repo_map[r_url]
            st_entry = suites_plan.setdefault(
                sid,
                {
                    "suite_id": sid,
                    "title": nested_by_url.get(r_url, {}).get("folder_name") or sid,
                    "repo_url": r_url,
                    "monorepo_source_path": nested_by_url.get(r_url, {}).get("path"),
                    "primary_variant": nested_by_url.get(r_url, {}).get("recommended_primary_variant") or "skills",
                    "has_parallel_variants": nested_by_url.get(r_url, {}).get("has_parallel_variants", False),
                    "default_category": item["suggested_category"],
                    "flattened_dirs_to_absorb": [],
                    "shared_dirs_to_absorb": [],
                },
            )
            st_entry["flattened_dirs_to_absorb"].append(
                {
                    "agent": item["agent"],
                    "folder_name": item["folder_name"],
                    "path": item["path"],
                    "tree_hash": item["tree_hash"],
                    "drifted_from_monorepo": item["drifted_from_monorepo"],
                    "suggested_category": item["suggested_category"],
                }
            )
            for sref in item["sibling_shared_refs"]:
                if sref in shared_lookup and shared_lookup[sref] not in st_entry["shared_dirs_to_absorb"]:
                    st_entry["shared_dirs_to_absorb"].append(shared_lookup[sref])
            continue

        # 独立单技能：自动合并跨 Agent 完全相同哈希的重复拷贝
        if cname in standalone_plan:
            existing = standalone_plan[cname]
            if existing["tree_hash"] == item["tree_hash"]:
                dedup_redundant_flat_paths.append(
                    {"canonical_name": cname, "agent": item["agent"], "path": item["path"], "reason": "exact_hash_duplicate"}
                )
                continue
            skill_id = f"{item['agent']}--{cname}"
        else:
            skill_id = cname

        # 若该单技能实际上是指向同级单技能外壳克隆仓的联接，且外层仓已进 suites_plan（仅含1个技能），则将其还原为带仓库链接的独立单技能
        if item.get("matched_monorepo"):
            mono_sid = re.sub(r"[^a-z0-9_-]+", "-", item["matched_monorepo"].lower()).strip("-")
            if mono_sid in suites_plan and not suites_plan[mono_sid]["flattened_dirs_to_absorb"]:
                mono_info = suites_plan.pop(mono_sid)
                if mono_info.get("monorepo_source_path"):
                    dedup_redundant_flat_paths.append(
                        {
                            "canonical_name": cname,
                            "agent": item["agent"],
                            "path": mono_info["monorepo_source_path"],
                            "reason": "single_skill_wrapper_repo_moved_to_sources",
                        }
                    )

        # 读取本地脱敏配置（local.yaml）中的个人常驻偏好与自定义仓库映射
        res_defaults = cp.settings.get("personal_residency_defaults") or {}
        always_on_map = res_defaults.get("always_on") or {}
        pinned_set = set(res_defaults.get("pinned") or [])
        custom_repos = cp.settings.get("custom_repo_mappings") or {}

        if skill_id in always_on_map or cname in always_on_map:
            init_res = "always_on"
            init_reason = str(always_on_map.get(skill_id) or always_on_map.get(cname))
        elif skill_id in pinned_set or cname in pinned_set:
            init_res = "pinned"
            init_reason = ""
        else:
            init_res = "on_demand"
            init_reason = ""

        resolved_ref = r_url or custom_repos.get(skill_id) or custom_repos.get(cname) or cname

        standalone_plan[skill_id] = {
            "skill_id": skill_id,
            "canonical_name": cname,
            "source_path": item["path"],
            "agent": item["agent"],
            "tree_hash": item["tree_hash"],
            "source_type": "local_authored" if (item["origin_kind"] == "local_authored" and not resolved_ref.startswith("http")) else "external_git",
            "source_ref": resolved_ref,
            "category": item["suggested_category"],
            "residency": init_res,
            "residency_reason": init_reason,
            "tags": [],
        }

    return {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "scanned_agents": inv["scanned_agents"],
        "readonly_host_builtins_preserved": len(inv["host_builtins_readonly"]),
        "suites": list(suites_plan.values()),
        "standalone_skills": list(standalone_plan.values()),
        "redundant_paths_to_backup_only": dedup_redundant_flat_paths,
        "related_skill_families_hint": inv["related_skill_families"],
    }


def _backup_and_remove_flat_entry(src_path: Path, backup_root: Path, agent_name: str) -> dict[str, Any]:
    """将原平铺目录或链接安全移入事务备份区（绝不直接物理销毁），并记录精确元数据供一键字节级回滚。"""
    rel_slot = f"{agent_name}__{src_path.name}"
    b_dest = backup_root / "entries" / rel_slot
    b_dest.parent.mkdir(parents=True, exist_ok=True)

    was_link = is_dir_link(src_path)
    link_target = str(read_link_target(src_path)) if was_link else None
    thash = compute_tree_hash(src_path) if src_path.is_dir() else None

    if was_link:
        remove_dir_link(src_path)
    elif src_path.exists():
        shutil.move(str(src_path), str(b_dest))

    return {
        "agent": agent_name,
        "original_path": str(src_path),
        "backup_path": None if was_link else str(b_dest),
        "was_link": was_link,
        "link_target": link_target,
        "tree_hash": thash,
    }


def cmd_discover(cp: ControlPlane, args: argparse.Namespace) -> None:
    inv = discover_host_inventory(cp, args.agents, args.probe_remote)
    if args.out:
        out_p = Path(args.out).expanduser().resolve()
        atomic_write_json(out_p, inv)
    emit_output(inv if args.full else {k: v for k, v in inv.items() if k != "flat_skills"}, args.json)


def cmd_update_plan(cp: ControlPlane, args: argparse.Namespace) -> None:
    """确定性修订迁移计划 JSON（分类校准、常驻设定、仓库链接补录、相似簇消歧标注、自研家族组套），杜绝 LLM 手拼 JSON。"""
    plan_file = Path(args.plan).expanduser().resolve()
    plan = load_json(plan_file)
    taxonomy = Taxonomy.load(cp)

    standalone_by_id: dict[str, dict[str, Any]] = {s["skill_id"]: s for s in plan.get("standalone_skills", [])}
    suites_by_id: dict[str, dict[str, Any]] = {s["suite_id"]: s for s in plan.get("suites", [])}
    changes: list[str] = []

    def _find_skill_target(sid: str) -> dict[str, Any]:
        if sid in standalone_by_id:
            return standalone_by_id[sid]
        for st in suites_by_id.values():
            for fitem in st.get("flattened_dirs_to_absorb", []):
                if fitem["folder_name"] == sid:
                    return fitem
            if sid in st.get("member_overrides", {}):
                return st["member_overrides"][sid]
        # 若为尚未展开的整仓子技能（如 monorepo 内的成员），允许直接挂入指定套件（格式 <suite_id>/<skill_name>）
        if "/" in sid:
            st_key, m_name = sid.split("/", 1)
            if st_key in suites_by_id:
                return suites_by_id[st_key].setdefault("member_overrides", {}).setdefault(m_name, {})
        raise KeyError(f"在迁移计划中未找到技能 '{sid}'")

    for expr in args.rename_suite or []:
        old_id, new_id = [x.strip() for x in expr.split("=", 1)]
        if old_id not in suites_by_id:
            raise KeyError(f"未找到待重命名的套件 '{old_id}'")
        st_obj = suites_by_id.pop(old_id)
        st_obj["suite_id"] = new_id
        suites_by_id[new_id] = st_obj
        changes.append(f"rename_suite:{old_id}->{new_id}")

    for arch_id in args.archive_on_import or []:
        tgt = _find_skill_target(arch_id.strip())
        tgt["archive_on_import"] = True
        changes.append(f"archive_on_import:{arch_id.strip()}")

    for expr in args.set_category or []:
        sid, cat = [x.strip() for x in expr.split("=", 1)]
        valid_cat = "/".join(taxonomy.validate(cat))
        tgt = _find_skill_target(sid)
        if "category" in tgt:
            tgt["category"] = valid_cat
        else:
            tgt["suggested_category"] = valid_cat
        changes.append(f"category:{sid}->{valid_cat}")

    for expr in args.set_residency or []:
        sid, rest = [x.strip() for x in expr.split("=", 1)]
        mode, _, reason = rest.partition(":")
        if mode not in ("on_demand", "pinned", "always_on"):
            raise ValueError(f"非法驻留模式: {mode}")
        if mode == "always_on" and not reason.strip():
            raise ValueError(f"将 '{sid}' 设为 always_on 时必须以 'always_on:<理由>' 格式提供常驻理由。")
        tgt = _find_skill_target(sid)
        tgt["residency"] = mode
        tgt["residency_reason"] = reason.strip()
        changes.append(f"residency:{sid}->{mode}")

    for expr in args.set_repo or []:
        sid, val = [x.strip() for x in expr.split("=", 1)]
        tgt = _find_skill_target(sid)
        if val == "local_authored":
            tgt["source_type"] = "local_authored"
            tgt["source_ref"] = sid
        else:
            tgt["source_type"] = "external_git"
            tgt["source_ref"] = val
        changes.append(f"repo:{sid}->{val}")

    for expr in args.set_cluster or []:
        sid, spec = [x.strip() for x in expr.split("=", 1)]
        parts = [p.strip() for p in spec.split("|")]
        if len(parts) < 3:
            raise ValueError("--set-cluster 格式须为 '<skill_id>=<group>|<primary|specialized|deprecated>|<routing_hint>[|<superseded_by>]'")
        grp, role, hint = parts[0], parts[1], parts[2]
        sup = parts[3] if len(parts) >= 4 and parts[3] else None
        if role not in ("primary", "specialized", "deprecated"):
            raise ValueError(f"非法簇角色: {role}")
        tgt = _find_skill_target(sid)
        tgt["conflict_group"] = grp
        tgt["role_in_cluster"] = role
        tgt["routing_hint"] = hint
        tgt["superseded_by"] = sup
        changes.append(f"cluster:{sid}->{grp}({role})")

    for expr in args.set_suite_variant or []:
        st_id, var = [x.strip() for x in expr.split("=", 1)]
        if st_id not in suites_by_id:
            raise KeyError(f"未找到套件 '{st_id}'")
        suites_by_id[st_id]["primary_variant"] = var
        changes.append(f"suite_variant:{st_id}->{var}")

    for spec in args.form_suite or []:
        # 格式: <suite_id>:<title>:<id1,id2,...>:<default_category>
        sparts = [p.strip() for p in spec.split(":", 3)]
        if len(sparts) < 4:
            raise ValueError("--form-suite 格式须为 '<suite_id>:<标题>:<id1,id2,...>:<默认多级类目>'")
        st_id, title, csv_ids, def_cat = sparts
        valid_def_cat = "/".join(taxonomy.validate(def_cat))
        member_ids = [m.strip() for m in csv_ids.split(",") if m.strip()]
        absorbed = []
        for mid in member_ids:
            if mid not in standalone_by_id:
                raise KeyError(f"独立技能列表中不存在 '{mid}'，无法组入套件 '{st_id}'")
            sk_obj = standalone_by_id.pop(mid)
            absorbed.append(
                {
                    "agent": sk_obj["agent"],
                    "folder_name": sk_obj["canonical_name"],
                    "path": sk_obj["source_path"],
                    "tree_hash": sk_obj["tree_hash"],
                    "drifted_from_monorepo": False,
                    "suggested_category": sk_obj["category"],
                    "source_type": sk_obj.get("source_type", "local_authored"),
                    "source_ref": sk_obj.get("source_ref"),
                    "residency": sk_obj.get("residency", "on_demand"),
                    "residency_reason": sk_obj.get("residency_reason", ""),
                    "conflict_group": sk_obj.get("conflict_group"),
                    "role_in_cluster": sk_obj.get("role_in_cluster", "primary"),
                    "routing_hint": sk_obj.get("routing_hint", ""),
                    "superseded_by": sk_obj.get("superseded_by"),
                }
            )
        suites_by_id[st_id] = {
            "suite_id": st_id,
            "title": title,
            "repo_url": None,
            "monorepo_source_path": None,
            "primary_variant": "skills",
            "has_parallel_variants": False,
            "default_category": valid_def_cat,
            "flattened_dirs_to_absorb": absorbed,
            "shared_dirs_to_absorb": [],
        }
        changes.append(f"formed_suite:{st_id}({len(absorbed)} skills)")

    for ex_id in args.exclude_skill or []:
        ex_id = ex_id.strip()
        if ex_id in standalone_by_id:
            standalone_by_id.pop(ex_id)
            changes.append(f"excluded:{ex_id}")

    plan["suites"] = list(suites_by_id.values())
    plan["standalone_skills"] = list(standalone_by_id.values())
    plan["updated_at"] = utc_now_iso()
    atomic_write_json(plan_file, plan)
    emit_output({"status": "plan_updated", "plan_file": str(plan_file), "changes": changes}, args.json)


def cmd_generate_plan(cp: ControlPlane, args: argparse.Namespace) -> None:
    inv = discover_host_inventory(cp, args.agents, args.probe_remote)
    plan = build_migration_plan(cp, inv)
    out_p = Path(args.out).expanduser().resolve()
    atomic_write_json(out_p, plan)
    emit_output(
        {
            "status": "plan_generated",
            "plan_file": str(out_p),
            "suites_count": len(plan["suites"]),
            "standalone_skills_count": len(plan["standalone_skills"]),
            "dedup_redundant_count": len(plan["redundant_paths_to_backup_only"]),
            "readonly_builtins_untouched": plan["readonly_host_builtins_preserved"],
        },
        args.json,
    )


def cmd_organize(cp: ControlPlane, args: argparse.Namespace) -> None:
    """正向转换（扁平化 -> 组织化）：按审阅后的 plan 或自动探测蓝图，在事务备份保护下迁入 vault/ 并挂载管家软链。"""
    if args.plan:
        plan = load_json(Path(args.plan).expanduser().resolve())
    else:
        inv = discover_host_inventory(cp, args.agents, False)
        plan = build_migration_plan(cp, inv)

    affected_flat_paths: list[str] = []
    for st in plan.get("suites", []):
        if st.get("monorepo_source_path"):
            affected_flat_paths.append(st["monorepo_source_path"])
        for fitem in st.get("flattened_dirs_to_absorb", []):
            affected_flat_paths.append(fitem["path"])
        for sdir in st.get("shared_dirs_to_absorb", []):
            affected_flat_paths.append(sdir)
    for sk in plan.get("standalone_skills", []):
        affected_flat_paths.append(sk["source_path"])
    for red in plan.get("redundant_paths_to_backup_only", []):
        affected_flat_paths.append(red["path"])

    preview = {
        "direction": "flat_to_organized",
        "control_plane": str(cp.root),
        "suites_to_organize": [s["suite_id"] for s in plan.get("suites", [])],
        "standalone_skills_count": len(plan.get("standalone_skills", [])),
        "affected_flat_paths_count": len(affected_flat_paths),
        "affected_flat_paths_sample": affected_flat_paths[:20],
        "readonly_builtins_preserved": plan.get("readonly_host_builtins_preserved", 0),
    }

    if args.dry_run or not args.confirm:
        emit_output(
            {
                "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                "warning": "批量将扁平化目录转换为组织化控制面属于高危结构变更！原文件将全部移入 backups/ 事务包可一键回滚，确认后请加 --confirm 执行。",
                **preview,
            },
            args.json,
        )
        if not args.dry_run and not args.confirm:
            sys.exit(2)
        return

    # 确保控制面初始化就绪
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
    default_tax = bundled_repo_root() / "config" / "taxonomy.yaml"
    if not cp.taxonomy_path.exists() and default_tax.exists():
        shutil.copyfile(default_tax, cp.taxonomy_path)

    taxonomy = Taxonomy.load(cp)
    reg = load_registry(cp)
    now = utc_now_iso()
    tx_id = "tx-" + re.sub(r"[^0-9]", "", now)
    backup_root = cp.root / "backups" / tx_id
    backup_root.mkdir(parents=True, exist_ok=True)
    backed_up_records: list[dict[str, Any]] = []

    # 第一步：导入并收敛所有成套技能集（Suite）
    for st in plan.get("suites", []):
        sid = st["suite_id"]
        suite_root = cp.suites_dir / sid
        suite_root.mkdir(parents=True, exist_ok=True)
        default_cat = "/".join(taxonomy.validate(st["default_category"]))
        shared_names: list[str] = []

        # 吸收平铺区同级共享目录（如 shared-references）
        for sh_raw in st.get("shared_dirs_to_absorb", []):
            sh_p = Path(sh_raw)
            if sh_p.is_dir():
                copy_clean_skill_tree(sh_p, suite_root / sh_p.name)
                if sh_p.name not in shared_names:
                    shared_names.append(sh_p.name)

        mono_raw = st.get("monorepo_source_path")
        mono_p = Path(mono_raw) if mono_raw else None
        unindexed_vars: list[str] = []

        # 若平铺区已展开具体子技能，优先以实际平铺子技能为准入库（完整保留用户对平铺文件的可能改动！）
        absorbed_names: set[str] = set()
        for fitem in st.get("flattened_dirs_to_absorb", []):
            fp = Path(fitem["path"])
            if not fp.is_dir():
                continue
            fm = parse_skill_frontmatter(fp / "SKILL.md")
            cname = fm["name"]
            final_id = f"{sid}--{cname}" if (cname in reg["skills"] and reg["skills"][cname].get("suite_id") != sid) else cname
            dest_dir = suite_root / final_id
            copy_clean_skill_tree(fp, dest_dir)
            thash = compute_tree_hash(dest_dir)
            cat = "/".join(taxonomy.validate(fitem.get("suggested_category") or default_cat))

            f_res = fitem.get("residency", "on_demand")
            to_arch = bool(fitem.get("archive_on_import"))
            if to_arch:
                arch_dest = cp.archive_dir / final_id
                if arch_dest.exists():
                    shutil.rmtree(arch_dest)
                shutil.move(str(dest_dir), str(arch_dest))
                v_logical = cp.to_logical_path(arch_dest)
                prev_logical = cp.to_logical_path(dest_dir)
                f_status = "archived"
                f_res = "on_demand"
            else:
                v_logical = cp.to_logical_path(dest_dir)
                prev_logical = None
                f_status = (
                    "locally_modified"
                    if fitem.get("drifted_from_monorepo")
                    else ("pinned" if f_res in ("pinned", "always_on") else "vaulted")
                )

            entry_obj = {
                "canonical_name": cname,
                "source_type": fitem.get("source_type") or ("external_git" if st.get("repo_url") else "local_authored"),
                "source_ref": fitem.get("source_ref") or f"{st.get('repo_url') or sid}@{cname}",
                "origin_skill_id": None,
                "status": f_status,
                "residency": f_res,
                "residency_reason": fitem.get("residency_reason", ""),
                "mounted_agents": [],
                "category": cat,
                "suite_id": sid,
                "suite_category": None,
                "tags": [sid],
                "description": fm["description"],
                "routing_hint": fitem.get("routing_hint", ""),
                "conflict_group": fitem.get("conflict_group"),
                "role_in_cluster": fitem.get("role_in_cluster", "primary"),
                "superseded_by": fitem.get("superseded_by"),
                "is_meta_skill": cat.startswith("meta/"),
                "vault_path": v_logical,
                "upstream_hash": thash,
                "local_hash": thash,
                "installed_at": now,
                "last_updated_at": now,
                "usage_count": 0,
                "last_used_at": None,
            }
            if prev_logical:
                entry_obj["previous_vault_path"] = prev_logical
                entry_obj["previous_status"] = "vaulted"
            reg["skills"][final_id] = entry_obj
            absorbed_names.add(cname)
            absorbed_names.add(fp.name)
            backed_up_records.append(_backup_and_remove_flat_entry(fp, backup_root, fitem["agent"]))

        # 若同时存在整仓克隆源目录（如尚未平铺展开的套件整仓，或带有其他未激活宿主变体的多技能仓）：补齐主变体未展开项，并将整仓移至 sources/ 与事务备份
        if mono_p and mono_p.is_dir():
            vinfo = detect_suite_variants(mono_p)
            pvar = st.get("primary_variant") or vinfo["recommended_primary_variant"]
            buckets = vinfo["variant_buckets"]
            unindexed_vars = [k for k in buckets if k != pvar]

            v_root_dir = mono_p if pvar == "." else (mono_p / pvar)
            for cand_p in ({mono_p, v_root_dir}):
                if cand_p.is_dir():
                    for sub in sorted(cand_p.iterdir()):
                        if sub.is_dir() and sub.name in cp.suite_shared_dir_names and sub.name not in shared_names:
                            copy_clean_skill_tree(sub, suite_root / sub.name)
                            shared_names.append(sub.name)

            if not absorbed_names and pvar in buckets:
                for sub_it in buckets[pvar]:
                    s_src = mono_p / sub_it["relative_dir"]
                    cname = sub_it["name"]
                    final_id = f"{sid}--{cname}" if cname in reg["skills"] else cname
                    nat_cat = None if sub_it["native_category"] == "general" else sub_it["native_category"]
                    dest_parent = (suite_root / nat_cat) if nat_cat else suite_root
                    dest_dir = dest_parent / final_id
                    copy_clean_skill_tree(s_src, dest_dir)
                    _ensure_suite_shared_links(suite_root, dest_parent, shared_names)
                    thash = compute_tree_hash(dest_dir)
                    fm = parse_skill_frontmatter(dest_dir / "SKILL.md")
                    ov = st.get("member_overrides", {}).get(cname, {})
                    cat = "/".join(
                        taxonomy.validate(
                            ov.get("category")
                            or ov.get("suggested_category")
                            or suggest_taxonomy_category(taxonomy, cname, fm["description"])
                        )
                    )
                    reg["skills"][final_id] = {
                        "canonical_name": cname,
                        "source_type": "external_git",
                        "source_ref": f"{st.get('repo_url') or sid}@{sub_it['relative_dir']}",
                        "origin_skill_id": None,
                        "status": "vaulted",
                        "residency": ov.get("residency", "on_demand"),
                        "residency_reason": ov.get("residency_reason", ""),
                        "mounted_agents": [],
                        "category": cat,
                        "suite_id": sid,
                        "suite_category": nat_cat,
                        "tags": [sid],
                        "description": fm["description"],
                        "routing_hint": ov.get("routing_hint", ""),
                        "conflict_group": ov.get("conflict_group"),
                        "role_in_cluster": ov.get("role_in_cluster", "primary"),
                        "superseded_by": ov.get("superseded_by"),
                        "is_meta_skill": cat.startswith("meta/"),
                        "vault_path": cp.to_logical_path(dest_dir),
                        "upstream_hash": thash,
                        "local_hash": thash,
                        "installed_at": now,
                        "last_updated_at": now,
                        "usage_count": 0,
                        "last_used_at": None,
                    }

            # 备份未激活平行变体至 sources/<sid>/ 备查
            if unindexed_vars:
                for vr in unindexed_vars:
                    v_src = mono_p / vr
                    if v_src.is_dir():
                        copy_clean_skill_tree(v_src, cp.sources_dir / sid / vr.replace("/", "__"))

            backed_up_records.append(_backup_and_remove_flat_entry(mono_p, backup_root, "monorepo"))

        for sh_raw in st.get("shared_dirs_to_absorb", []):
            sh_p = Path(sh_raw)
            if sh_p.exists() or is_dir_link(sh_p):
                backed_up_records.append(_backup_and_remove_flat_entry(sh_p, backup_root, "shared"))

        reg["suites"][sid] = {
            "title": st.get("title") or sid,
            "source_type": "external_git",
            "source_ref": st.get("repo_url") or sid,
            "description": f"由本机存量套件聚合纳管（来源: {st.get('repo_url') or sid}）",
            "vault_root": cp.to_logical_path(suite_root),
            "primary_variant": st.get("primary_variant", "skills"),
            "unindexed_variants": unindexed_vars,
            "agent_variants": {},
            "shared_dirs": shared_names,
            "entrypoints": [],
            "preserve_native_taxonomy": True,
            "installed_at": now,
        }

    # 第二步：导入所有独立单技能（含第三方与本机自研）
    # 注意：先完成全部技能的文件复制入库（防止某个指向单技能父仓库的 Junction 在父仓库被备份移走后失效），再统一移走冗余目录！
    for sk in plan.get("standalone_skills", []):
        sp = Path(sk["source_path"])
        if not sp.is_dir():
            continue
        final_id = sk["skill_id"]
        cat_parts = taxonomy.validate(sk["category"])
        cat = "/".join(cat_parts)
        dest_dir = cp.vault_dir.joinpath(*cat_parts, final_id)
        copy_clean_skill_tree(sp, dest_dir)
        thash = compute_tree_hash(dest_dir)
        fm = parse_skill_frontmatter(dest_dir / "SKILL.md")
        res = sk.get("residency", "on_demand")

        reg["skills"][final_id] = {
            "canonical_name": sk.get("canonical_name") or fm["name"],
            "source_type": sk.get("source_type", "external_git"),
            "source_ref": sk.get("source_ref") or final_id,
            "origin_skill_id": None,
            "status": "pinned" if res in ("pinned", "always_on") else "vaulted",
            "residency": res,
            "residency_reason": sk.get("residency_reason", ""),
            "mounted_agents": [],
            "category": cat,
            "suite_id": None,
            "suite_category": None,
            "tags": sk.get("tags", []),
            "description": fm["description"],
            "routing_hint": sk.get("routing_hint", ""),
            "conflict_group": sk.get("conflict_group"),
            "role_in_cluster": sk.get("role_in_cluster", "primary"),
            "superseded_by": sk.get("superseded_by"),
            "is_meta_skill": cat.startswith("meta/"),
            "vault_path": cp.to_logical_path(dest_dir),
            "upstream_hash": thash,
            "local_hash": thash,
            "installed_at": now,
            "last_updated_at": now,
            "usage_count": 0,
            "last_used_at": None,
        }
        backed_up_records.append(_backup_and_remove_flat_entry(sp, backup_root, sk["agent"]))

    # 第三步：将跨 Agent 重复拷贝与单技能外层冗余仓安全移入事务备份区
    for red in plan.get("redundant_paths_to_backup_only", []):
        rp = Path(red["path"])
        if rp.exists() or is_dir_link(rp):
            backed_up_records.append(_backup_and_remove_flat_entry(rp, backup_root, red["agent"]))

    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)

    # 第四步：在目标 Agent 目录挂载唯一管家入口 skill-butler 并同步常驻技能软链
    targets_all, profiles, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, args.agents)
    butler_src = cp.butler_dir if (cp.butler_dir / "SKILL.md").is_file() else bundled_repo_root()
    mounted_butler_links: list[str] = []
    for ag_name, ag_dir in targets.items():
        b_link = ag_dir / BUTLER_ENTRY_NAME
        if not b_link.exists() and not is_dir_link(b_link):
            create_dir_link(butler_src, b_link)
            mounted_butler_links.append(str(b_link))

    sync_actions = _sync_agent_links(cp, reg, targets, profiles, dry_run=False)

    tx_manifest = {
        "tx_id": tx_id,
        "created_at": now,
        "mounted_butler_links": mounted_butler_links,
        "synced_skill_links": sync_actions,
        "backed_up_entries": backed_up_records,
    }
    atomic_write_json(backup_root / "transaction.json", tx_manifest)

    emit_output(
        {
            "status": "organized",
            "tx_id": tx_id,
            "transaction_manifest": str(backup_root / "transaction.json"),
            "suites_imported": len(plan.get("suites", [])),
            "skills_total_in_vault": len(reg["skills"]),
            "backed_up_flat_entries": len(backed_up_records),
            "mounted_butler_links": mounted_butler_links,
        },
        args.json,
    )


def cmd_flatten(cp: ControlPlane, args: argparse.Namespace) -> None:
    """逆向转换（组织化 -> 扁平化）：将全部或指定范围的组织化技能导出还原为传统 Agent 扁平目录（自动补齐套件共享依赖目录）。"""
    reg = load_registry(cp)
    targets_all, _, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, args.agents)

    # 根据 --scope 筛选要转换回扁平形态的技能集合（支持 all / suite:<id> / category:<prefix> / skills:a,b）
    scope = args.scope.strip()
    selected_skills: dict[str, dict[str, Any]] = {}
    for sid, entry in sorted(reg["skills"].items()):
        if entry.get("status") == "archived":
            continue
        if scope == "all":
            selected_skills[sid] = entry
        elif scope.startswith("suite:") and entry.get("suite_id") == scope.split(":", 1)[1]:
            selected_skills[sid] = entry
        elif scope.startswith("category:") and entry.get("category", "").startswith(scope.split(":", 1)[1].strip("/")):
            selected_skills[sid] = entry
        elif scope.startswith("skills:") and sid in {x.strip() for x in scope.split(":", 1)[1].split(",")}:
            selected_skills[sid] = entry

    if not selected_skills:
        raise ValueError(f"在范围 '{scope}' 下未找到任何可扁平化导出的活跃技能。")

    planned_ops: list[dict[str, str]] = []
    shared_to_materialize: list[tuple[Path, Path]] = []

    for ag_name, ag_dir in targets.items():
        seen_shared: set[str] = set()
        for sid, entry in selected_skills.items():
            if sid in PROTECTED_AGENT_ENTRIES:
                continue
            dest = ag_dir / sid
            if dest.exists() and not is_dir_link(dest):
                raise FileExistsError(f"扁平化冲突拦截：'{dest}' 已存在非软链真实物理目录，拒绝静默覆盖！")
            planned_ops.append({"agent": ag_name, "skill_id": sid, "dest": str(dest), "mode": args.mode})

            # 若该技能来自包含 shared-references 等共享目录的套件且采用物理 copy 模式，自动在扁平目录同级物化该共享目录，确保 ../shared-references 不断裂！
            suite_id = entry.get("suite_id")
            if args.mode == "copy" and suite_id and suite_id in reg["suites"]:
                s_meta = reg["suites"][suite_id]
                s_root = cp.resolve_path(s_meta["vault_root"])
                for sh_name in s_meta.get("shared_dirs", []):
                    if sh_name not in seen_shared and (s_root / sh_name).is_dir():
                        seen_shared.add(sh_name)
                        shared_to_materialize.append((s_root / sh_name, ag_dir / sh_name))

    if args.dry_run or not args.confirm:
        emit_output(
            {
                "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                "direction": "organized_to_flat",
                "mode": args.mode,
                "scope": scope,
                "skills_to_flatten_count": len(selected_skills),
                "target_agents": list(targets.keys()),
                "unmount_butler": args.unmount_butler,
                "shared_dirs_to_materialize": [str(dst) for _, dst in shared_to_materialize],
                "sample_operations": planned_ops[:20],
                "warning": "即将把组织化技能铺平至目标 Agent 目录；确认无误后请附加 --confirm 执行。",
            },
            args.json,
        )
        if not args.dry_run and not args.confirm:
            sys.exit(2)
        return

    executed: list[str] = []
    for ag_name, ag_dir in targets.items():
        ag_dir.mkdir(parents=True, exist_ok=True)
        for sid, entry in selected_skills.items():
            src_dir = cp.resolve_path(entry["vault_path"])
            dest = ag_dir / sid
            if is_dir_link(dest):
                remove_dir_link(dest)
                entry["mounted_agents"] = sorted(set(entry.get("mounted_agents", [])) - {ag_name})
            if args.mode == "copy":
                copy_clean_skill_tree(src_dir, dest)
            else:
                create_dir_link(src_dir, dest)
            executed.append(str(dest))

        if args.unmount_butler:
            b_link = ag_dir / BUTLER_ENTRY_NAME
            if is_dir_link(b_link):
                remove_dir_link(b_link)

    for sh_src, sh_dst in shared_to_materialize:
        if is_dir_link(sh_dst):
            remove_dir_link(sh_dst)
        if not sh_dst.exists():
            copy_clean_skill_tree(sh_src, sh_dst)

    atomic_write_json(cp.registry_path, reg)
    emit_output(
        {
            "status": "flattened",
            "mode": args.mode,
            "flattened_entries_count": len(executed),
            "materialized_shared_dirs": [str(dst) for _, dst in shared_to_materialize],
            "butler_unmounted": args.unmount_butler,
        },
        args.json,
    )


def cmd_rollback(cp: ControlPlane, args: argparse.Namespace) -> None:
    """事务级原样回滚：根据 backups/<tx-id>/transaction.json 精确还原 organize 迁移前的所有原始扁平目录与软链。"""
    backups_dir = cp.root / "backups"
    if not backups_dir.is_dir():
        raise FileNotFoundError(f"未找到任何迁移事务备份目录: {backups_dir}")

    if args.tx == "latest":
        tx_dirs = sorted(d for d in backups_dir.iterdir() if d.is_dir() and (d / "transaction.json").is_file())
        if not tx_dirs:
            raise FileNotFoundError("没有任何可用的迁移事务记录。")
        tx_dir = tx_dirs[-1]
    else:
        tx_dir = backups_dir / args.tx

    tx_file = tx_dir / "transaction.json"
    if not tx_file.is_file():
        raise FileNotFoundError(f"未找到事务清单: {tx_file}")

    tx = load_json(tx_file)
    entries = tx.get("backed_up_entries", [])

    if args.dry_run or not args.confirm:
        emit_output(
            {
                "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                "tx_id": tx["tx_id"],
                "entries_to_restore_count": len(entries),
                "butler_links_to_remove": tx.get("mounted_butler_links", []),
                "sample_restore_paths": [e["original_path"] for e in entries[:15]],
                "warning": "即将回滚组织化迁移事务并原样恢复所有原始扁平文件，确认后请附加 --confirm 执行。",
            },
            args.json,
        )
        if not args.dry_run and not args.confirm:
            sys.exit(2)
        return

    # 先摘除本次事务挂载在 Agent 目录中的受管软链与 butler 入口
    targets_all, _, _ = load_agents_state(cp)
    for ag_dir in targets_all.values():
        if not ag_dir.is_dir():
            continue
        for child in list(ag_dir.iterdir()):
            if child.name in PROTECTED_AGENT_ENTRIES:
                continue
            if is_dir_link(child):
                tgt = read_link_target(child)
                try:
                    tgt.relative_to(cp.root)
                    remove_dir_link(child)
                except ValueError:
                    if str(child) in tx.get("mounted_butler_links", []):
                        remove_dir_link(child)

    # 先恢复实体目录（包括整仓克隆），再恢复曾指向它们的本地 Junction/Symlink
    plain_entries = [e for e in entries if not e.get("was_link")]
    link_entries = [e for e in entries if e.get("was_link")]

    restored_count = 0
    for item in plain_entries:
        orig = Path(item["original_path"])
        bpath = Path(item["backup_path"]) if item.get("backup_path") else None
        if bpath and bpath.exists():
            orig.parent.mkdir(parents=True, exist_ok=True)
            if orig.exists():
                raise FileExistsError(f"回滚安全拦截：原路径 '{orig}' 已存在新文件，拒绝覆盖。")
            shutil.move(str(bpath), str(orig))
            restored_count += 1

    for item in link_entries:
        orig = Path(item["original_path"])
        ltgt = Path(item["link_target"]) if item.get("link_target") else None
        if ltgt and ltgt.is_dir() and not orig.exists() and not is_dir_link(orig):
            create_dir_link(ltgt, orig)
            restored_count += 1

    emit_output({"status": "rolled_back", "tx_id": tx["tx_id"], "restored_entries_count": restored_count}, args.json)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Skill Butler 扁平存量技能探测溯源与‘扁平化 <-> 组织化’双向转换器")
    parser.add_argument("--root", help="控制面根目录（默认读取 SKILL_BUTLER_HOME 或 ~/.skill-butler）")
    parser.add_argument("--json", action="store_true", help="以标准 JSON 输出")
    sub = parser.add_subparsers(dest="command", required=True)

    p_disc = sub.add_parser("discover", help="只读识别本机已安装扁平技能（区分原生/第三方/自研，推断仓库链接与同源关联簇）")
    p_disc.add_argument("--agents", help="限定扫描的 Agent 列表（逗号分隔）")
    p_disc.add_argument("--probe-remote", action="store_true", help="对本地无仓库线索的技能可选查询 GitHub 公开搜索 API")
    p_disc.add_argument("--full", action="store_true", help="在终端完整展开每个单技能详情列表")
    p_disc.add_argument("--out", help="将完整探测报告保存至指定 JSON 文件路径")

    p_plan = sub.add_parser("generate-plan", help="基于探测与聚类结果生成可人工审阅修改的迁移计划 JSON")
    p_plan.add_argument("--out", required=True, help="输出计划文件路径（如 migration_plan.json）")
    p_plan.add_argument("--agents", help="限定扫描的 Agent 列表")
    p_plan.add_argument("--probe-remote", action="store_true")

    p_upd = sub.add_parser("update-plan", help="通过确定性参数修订迁移计划 JSON（杜绝手工拼接大型 JSON）")
    p_upd.add_argument("--plan", required=True, help="待修订的迁移计划 JSON 路径")
    p_upd.add_argument("--set-category", action="append", help="'<skill_id>=<L1/L2[/L3]>'")
    p_upd.add_argument("--set-residency", action="append", help="'<skill_id>=<on_demand|pinned|always_on[:reason]>'")
    p_upd.add_argument("--set-repo", action="append", help="'<skill_id>=<repo_url_or_local_authored>'")
    p_upd.add_argument("--set-cluster", action="append", help="'<skill_id>=<group>|<role>|<routing_hint>[|<superseded_by>]'")
    p_upd.add_argument("--set-suite-variant", action="append", help="'<suite_id>=<variant>'")
    p_upd.add_argument("--rename-suite", action="append", help="'<old_suite_id>=<new_suite_id>'")
    p_upd.add_argument("--archive-on-import", action="append", help="导入时直接软删除归档至 archive/ 的废弃技能名")
    p_upd.add_argument("--form-suite", action="append", help="'<suite_id>:<标题>:<id1,id2,...>:<默认多级类目>'")
    p_upd.add_argument("--exclude-skill", action="append", help="从本次迁移计划中排除不予改动的技能 ID")

    p_org = sub.add_parser("organize", help="正向转换（扁平化 -> 组织化）：在事务备份保护下迁入 vault/ 并切换按需挂载")
    p_org.add_argument("--plan", help="可选指定经人工审阅调整后的计划 JSON 文件")
    p_org.add_argument("--agents", help="目标 Agent 列表")
    p_org.add_argument("--dry-run", action="store_true")
    p_org.add_argument("--confirm", action="store_true")

    p_flat = sub.add_parser("flatten", help="逆向转换（组织化 -> 扁平化）：将组织化技能还原导出为原生扁平目录形态")
    p_flat.add_argument("--scope", default="all", help="转换范围：all | suite:<id> | category:<prefix> | skills:a,b")
    p_flat.add_argument("--mode", default="copy", choices=["copy", "symlink"], help="copy=独立物理目录脱离管家；symlink=全量平铺软链")
    p_flat.add_argument("--agents", help="导出到的目标 Agent 列表")
    p_flat.add_argument("--unmount-butler", action="store_true", help="同时摘除 skill-butler 软链，完全切回无管家原生扁平模式")
    p_flat.add_argument("--dry-run", action="store_true")
    p_flat.add_argument("--confirm", action="store_true")

    p_rb = sub.add_parser("rollback", help="事务级一键原样回滚：将 organize 转换精确还原回迁移前的历史现场")
    p_rb.add_argument("--tx", default="latest", help="事务 ID（默认 latest 最近一次）")
    p_rb.add_argument("--dry-run", action="store_true")
    p_rb.add_argument("--confirm", action="store_true")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    cp = ControlPlane(args.root)

    dispatch = {
        "discover": cmd_discover,
        "generate-plan": cmd_generate_plan,
        "update-plan": cmd_update_plan,
        "organize": cmd_organize,
        "flatten": cmd_flatten,
        "rollback": cmd_rollback,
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
