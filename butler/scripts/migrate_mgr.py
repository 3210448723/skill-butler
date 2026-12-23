#!/usr/bin/env python3
"""Skill Butler 存量扁平技能识别、仓库溯源、外部指针治理、关联聚类与“扁平化 <-> 组织化”双向无损转换引擎。"""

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
    ControlPlane,
    Taxonomy,
    _child_map,
    atomic_write_json,
    atomic_write_text,
    bundled_repo_root,
    compute_tree_hash,
    create_dir_link,
    emit_output,
    is_dir_link,
    load_json,
    normalize_cli_global_flags,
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
    infer_suite_entrypoints,
    load_registry,
    rebuild_derived_views,
)
from mount_mgr import (
    BUTLER_ENTRY_NAME,
    _sync_agent_links,
    load_agents_state,
    select_agents,
)

GENERIC_STEM_NOISE = frozenset(
    {"skill", "skills", "agent", "agents", "claude", "codex", "cursor", "tool", "tools", "ai"}
)

# 零样本分类时剔除的高频泛化英文虚词/噪声词（避免含 "model" / "system" / "workflow" 的英文技能误落入统计建模或系统设计）
CLASSIFY_STOPWORDS = GENERIC_STEM_NOISE | frozenset(
    {
        "model",
        "models",
        "modeling",
        "system",
        "systems",
        "workflow",
        "workflows",
        "using",
        "based",
        "with",
        "from",
        "into",
        "for",
        "and",
        "the",
        "that",
        "this",
        "when",
        "user",
        "users",
        "file",
        "files",
        "code",
        "data",
        "guide",
        "support",
        "supports",
        "auto",
        "loop",
        "pack",
        "suite",
        "general",
        "build",
        "create",
        "generate",
        "helper",
        "mode",
        "step",
        "steps",
        "task",
        "tasks",
    }
)

# 扫描技能内部引用的伴生隐藏目录（如 ~/.<tool>）时排除的通用宿主/系统目录
IGNORED_COMPANION_DOT_DIRS = frozenset(
    {
        ".claude",
        ".codex",
        ".agents",
        ".cursor",
        ".gemini",
        ".config",
        ".codeium",
        ".skill-butler",
        ".git",
        ".github",
        ".ssh",
        ".cache",
        ".local",
        ".npm",
        ".venv",
        ".vscode",
        ".idea",
        ".gnupg",
        ".cargo",
        ".rustup",
        ".env",
    }
)

COMPANION_POINTER_FILENAMES = frozenset({"repo", "repo.txt", "repo_root", "root", "path", "path.txt"})

DOT_PATH_RE = re.compile(
    r"(?:\$HOME|\$\{HOME\}|~|%USERPROFILE%|\$env:USERPROFILE)[/\\](\.[A-Za-z0-9][A-Za-z0-9_-]*)(?:[/\\]([A-Za-z0-9_./\\-]+))?"
)


def _normalize_repo_url_key(url: str | None) -> str:
    if not url:
        return ""
    return url.strip().rstrip("/").removesuffix(".git").lower()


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
    skill_stems = {
        t for t in re.split(r"[-_]+", f"{folder_lower}-{cname_lower}") if len(t) >= 3 and t not in GENERIC_STEM_NOISE
    }

    for fp in sorted(skill_dir.rglob("*")):
        if not fp.is_file() or any(p in HASH_IGNORED_NAMES for p in fp.parts):
            continue
        if fp.suffix.lower() not in (".md", ".json", ".yaml", ".yml", ".toml", ".lock", ".txt"):
            continue
        if fp.stat().st_size > 256_000:
            continue

        fname_low = fp.name.lower()
        is_meta_manifest = (
            "provenance" in fname_low
            or "lock" in fname_low
            or fname_low in ("package.json", "plugin.json", "marketplace.json", "manifest.json")
        )
        text = fp.read_text(encoding="utf-8", errors="replace")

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


def _classify_tokens(text: str) -> set[str]:
    """提取用于多级分类匹配的中英双语归一化词元（拆分连字符复合词、基础英文单复数词干归一并剔除泛化噪声词）。"""
    base = tokenize_terms(text)
    expanded: set[str] = set()
    for tok in base:
        if tok in CLASSIFY_STOPWORDS:
            continue
        expanded.add(tok)
        if re.match(r"^[a-z0-9][a-z0-9_-]*$", tok):
            for part in re.split(r"[-_]+", tok):
                if len(part) >= 2 and part not in CLASSIFY_STOPWORDS:
                    expanded.add(part)
                    if len(part) >= 5 and part.endswith("ies"):
                        stem = part[:-3] + "y"
                        if stem not in CLASSIFY_STOPWORDS:
                            expanded.add(stem)
                    elif len(part) >= 4 and part.endswith("s") and not part.endswith("ss"):
                        stem = part[:-1]
                        if len(stem) >= 3 and stem not in CLASSIFY_STOPWORDS:
                            expanded.add(stem)
    return expanded


def probe_github_remote_candidate(skill_name: str, local_description: str = "") -> dict[str, Any] | None:
    """可选在线检索钩子（仅在显式开启 --probe-remote 时调用）：检索同名公开仓库并校验远程描述/语种一致性，防同名异义误绑。"""
    q = urllib.parse.quote(f"{skill_name} in:name")
    api_url = f"https://api.github.com/search/repositories?q={q}&per_page=5"
    req = urllib.request.Request(
        api_url, headers={"Accept": "application/vnd.github+json", "User-Agent": "Skill-Butler/1.0"}
    )
    low = skill_name.lower()
    accepted_names = {low, f"{low}-skill", f"{low}-skills", f"skill-{low}"}
    local_toks = _classify_tokens(local_description)
    local_has_cjk = bool(re.search(r"[\u4e00-\u9fff]", local_description))

    candidates: list[tuple[int, dict[str, Any]]] = []
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            for item in data.get("items", []):
                rname = str(item.get("name") or "").lower()
                if rname not in accepted_names:
                    continue
                rdesc = " ".join(str(item.get("description") or "").split())
                rtoks = _classify_tokens(rdesc)
                remote_has_cjk = bool(re.search(r"[\u4e00-\u9fff]", rdesc))
                overlap = len(local_toks & rtoks)
                aligned = bool((overlap >= 2) or (local_has_cjk and remote_has_cjk and overlap >= 1))
                rank = (100 if aligned else 0) + overlap * 10 + (5 if rname == low else 3)
                candidates.append(
                    (
                        rank,
                        {
                            "url": item.get("html_url"),
                            "remote_description": rdesc[:160],
                            "aligned": aligned,
                        },
                    )
                )
    except Exception:
        return None

    if not candidates:
        return None
    candidates.sort(key=lambda x: -x[0])
    return candidates[0][1]


def suggest_taxonomy_category(taxonomy: Taxonomy, name: str, description: str) -> str:
    """基于 taxonomy.yaml 全节点中英双语词元（title + summary + keywords）重合度，零硬编码推荐规范多级分类。"""
    name_tokens = _classify_tokens(name)
    skill_tokens = name_tokens | _classify_tokens(description)
    best_path = "engineering/quality-testing/automated-testing"
    best_score = -1.0

    def _walk(curr_map: dict[str, Any], prefix: list[str]) -> None:
        nonlocal best_path, best_score
        for key, node in curr_map.items():
            path_parts = [*prefix, key]
            children = _child_map(node)
            if len(path_parts) >= 2:
                node_text = (
                    f"{' '.join(path_parts)} {node.get('title', '')} "
                    f"{node.get('summary', '')} {node.get('keywords', '')}"
                )
                ntoks = _classify_tokens(node_text)
                overlap = len(skill_tokens & ntoks)
                name_overlap = len(name_tokens & ntoks)
                depth_bonus = 0.35 if len(path_parts) >= 3 and overlap > 0 else 0.0
                score = overlap + (0.6 * name_overlap) + depth_bonus
                if score > best_score:
                    best_score = score
                    best_path = "/".join(path_parts)
            if children:
                _walk(children, path_parts)

    _walk(taxonomy.domains, [])
    return best_path


# ─── 外部指针与伴生运行时治理引擎 ──────────────────────────────────────────────


def _redact_sensitive_preview(line: str) -> str:
    """对外部配置文件命中行做脱敏截断预览，防止任何密钥或 Token 出现在扫描摘要中。"""
    redacted = re.sub(
        r"(?i)(\b(?:api[_-]?key|token|secret|password|authorization)\b\s*[:=]\s*)([^\s\"',;]+|\"[^\"]*\"|'[^']*')",
        r"\1<REDACTED>",
        line.strip(),
    )
    redacted = re.sub(r"\bsk-[A-Za-z0-9_-]{10,}\b", "<REDACTED_KEY>", redacted)
    return redacted[:180]


def _is_command_history_line(line: str) -> bool:
    """排除宿主权限白名单或历史 Shell 命令字符串（如 Claude settings.local.json 中的 'Bash(mkdir -p ...)'）。"""
    s = line.strip()
    if re.search(r'"(?:Bash|PowerShell|Cmd)\s*\(', s):
        return True
    if re.search(r"\b(?:mkdir\s+-p|rm\s+-rf|ls\s+-la|cp\s+-r)\b", s):
        return True
    return False


def extract_skill_declared_dot_paths(
    skill_sources: list[tuple[str, Path, str | None]],
    home_dir: Path | None = None,
) -> tuple[dict[Path, list[str]], list[dict[str, Any]]]:
    """从技能文档与脚本中零硬编码自发现引用的外部伴生隐藏目录（如 ~/.<tool>）与全局指针文件（如 ~/.<tool>/repo）。"""
    resolved_home = (home_dir or Path.home()).expanduser().resolve()
    companion_dirs: dict[Path, set[str]] = {}
    declared_pointers: dict[Path, dict[str, Any]] = {}

    for owner_label, sdir, suite_id in skill_sources:
        if not sdir.is_dir():
            continue
        for fp in sorted(sdir.rglob("*")):
            if not fp.is_file() or any(p in HASH_IGNORED_NAMES for p in fp.parts):
                continue
            if fp.suffix.lower() not in (".md", ".py", ".sh", ".ps1", ".yaml", ".yml", ".json"):
                continue
            try:
                if fp.stat().st_size > 256_000:
                    continue
                txt = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            for match in DOT_PATH_RE.finditer(txt):
                dot_name = match.group(1).rstrip(".,;:'\"`)>]")
                if dot_name.lower() in IGNORED_COMPANION_DOT_DIRS or len(dot_name) < 3:
                    continue
                dot_dir = (resolved_home / dot_name).resolve()
                companion_dirs.setdefault(dot_dir, set()).add(owner_label)

                raw_sub = (match.group(2) or "").rstrip(".,;:'\"`)>]/\\")
                if raw_sub:
                    sub_norm = raw_sub.replace("\\", "/")
                    base_name = sub_norm.split("/")[-1].lower()
                    if base_name in COMPANION_POINTER_FILENAMES and len(sub_norm.split("/")) <= 2:
                        pfile = (dot_dir / sub_norm).resolve()
                        rec = declared_pointers.setdefault(
                            pfile,
                            {
                                "file_path": pfile,
                                "dot_dir": dot_dir,
                                "rel_subpath": sub_norm,
                                "suite_id": suite_id,
                                "owners": set(),
                            },
                        )
                        rec["owners"].add(owner_label)
                        if suite_id and not rec.get("suite_id"):
                            rec["suite_id"] = suite_id

    comp_out = {k: sorted(v) for k, v in sorted(companion_dirs.items(), key=lambda x: str(x[0]))}
    decl_out = [
        {**v, "owners": sorted(v["owners"])}
        for _, v in sorted(declared_pointers.items(), key=lambda x: str(x[0]))
    ]
    return comp_out, decl_out


def _build_path_boundary_regex(needle: str) -> re.Pattern[str]:
    """构建带路径末尾边界约束的匹配正则，防止 '.../skill-a' 误匹配前缀相同的 '.../skill-abc'。"""
    flags = re.IGNORECASE if os.name == "nt" else 0
    return re.compile(re.escape(needle) + r"(?=$|[\s\"'`,;)\]>/\\])", flags)


def scan_external_pointers(
    cp: ControlPlane,
    path_mappings: list[dict[str, Any]],
    skill_sources: list[tuple[str, Path, str | None]],
    suite_canonical_repos: dict[str, str] | None = None,
    extra_scan_paths: list[Path] | None = None,
    protected_agent_dirs: list[Path] | None = None,
) -> dict[str, Any]:
    """扫描宿主配置文件与技能自声明伴生目录中的外部路径指针（支持纯路径指针文件、结构化配置与外部符号链接/Junction）。"""
    suite_repos = suite_canonical_repos or {}
    comp_dirs, declared_pointers = extract_skill_declared_dot_paths(skill_sources)

    env_override = os.environ.get("SKILL_BUTLER_POINTER_PATHS")
    if env_override is not None:
        configured_roots = [
            Path(p.strip()).expanduser().resolve()
            for p in env_override.split(os.pathsep)
            if p.strip()
        ]
    else:
        configured_roots = [Path(p).expanduser().resolve() for p in cp.external_pointer_scan_paths]

    scan_roots: list[Path] = []
    seen_roots: set[Path] = set()
    for cand in [*configured_roots, *comp_dirs.keys(), *(extra_scan_paths or [])]:
        rc = cand.resolve()
        if rc not in seen_roots and (rc.exists() or is_dir_link(rc)):
            seen_roots.add(rc)
            scan_roots.append(rc)

    excluded_trees = [cp.root.resolve(), *(d.resolve() for d in (protected_agent_dirs or []))]

    def _is_inside_excluded(p: Path) -> bool:
        rp = p.resolve()
        for ex in excluded_trees:
            try:
                rp.relative_to(ex)
                return True
            except ValueError:
                continue
        return False

    # 按旧路径长度降序排列，确保具体子目录/整仓路径优先于上层父目录命中
    sorted_mappings = sorted(path_mappings, key=lambda m: -len(str(m["old_path"])))

    active_pointers: list[dict[str, Any]] = []
    ignored_history: list[dict[str, Any]] = []
    seen_files: set[Path] = set()

    def _inspect_entry(entry_path: Path) -> None:
        if is_dir_link(entry_path):
            tgt = read_link_target(entry_path)
            for m in sorted_mappings:
                old_p = Path(m["old_path"]).resolve()
                try:
                    rel = tgt.relative_to(old_p)
                except ValueError:
                    continue
                new_base = Path(m["new_path"]).resolve() if m.get("new_path") else None
                proposed = str((new_base / rel).resolve()) if new_base else None
                active_pointers.append(
                    {
                        "pointer_file": str(entry_path),
                        "pointer_type": "dir_link",
                        "target_id": m.get("id", ""),
                        "matched_old_path": str(tgt),
                        "proposed_new_path": proposed,
                        "replacements": [{"old_path": str(tgt), "new_path": proposed, "target_id": m.get("id", "")}]
                        if proposed
                        else [],
                        "line_preview": f"<dir_link> -> {tgt}",
                    }
                )
                return
            return

        if not entry_path.is_file():
            return
        resolved_fp = entry_path.resolve()
        if resolved_fp in seen_files or _is_inside_excluded(resolved_fp):
            return
        seen_files.add(resolved_fp)

        fname_low = resolved_fp.name.lower()
        if fname_low == ".env" or fname_low.startswith(".env.") or fname_low.endswith((".pyc", ".pyo", ".exe", ".dll", ".so", ".dylib")):
            return
        try:
            st = resolved_fp.stat()
            if st.st_size == 0 or st.st_size > 512_000:
                return
            raw = resolved_fp.read_bytes()
        except OSError:
            return
        if b"\x00" in raw:
            return

        text = raw.decode("utf-8-sig", errors="replace")
        lines = text.splitlines()
        file_replacements: list[dict[str, Any]] = []
        preview_samples: list[str] = []
        history_only_hits: list[str] = []

        # 为避免外层父路径重复捕获已被具体子技能/整仓捕获的位置，在工作副本上遮罩已命中的长路径
        working_text = text
        for m in sorted_mappings:
            old_p = Path(m["old_path"]).resolve()
            variants = []
            for v in (
                str(old_p).replace("\\", "\\\\"),
                old_p.as_posix(),
                str(old_p),
            ):
                if v and v not in variants:
                    variants.append(v)

            matched_variant = None
            for v in variants:
                pat = _build_path_boundary_regex(v)
                if pat.search(working_text):
                    matched_variant = v
                    working_text = pat.sub("<MATCHED_PATH>", working_text)
                    break

            if not matched_variant:
                continue

            v_pat = _build_path_boundary_regex(matched_variant)
            real_lines: list[str] = []
            hist_lines: list[str] = []
            for ln in lines:
                if v_pat.search(ln):
                    if _is_command_history_line(ln):
                        hist_lines.append(ln)
                    else:
                        real_lines.append(ln)

            if real_lines:
                file_replacements.append(
                    {
                        "old_path": str(old_p),
                        "new_path": m.get("new_path"),
                        "target_id": m.get("id", ""),
                        "kind": m.get("kind", ""),
                    }
                )
                if len(preview_samples) < 3:
                    preview_samples.append(_redact_sensitive_preview(real_lines[0]))
            elif hist_lines:
                history_only_hits.append(_redact_sensitive_preview(hist_lines[0]))

        if file_replacements:
            stripped = text.strip().strip("\"'")
            is_pure = len(lines) <= 2 and any(
                stripped.lower().startswith(r["old_path"].lower())
                or stripped.lower().startswith(Path(r["old_path"]).as_posix().lower())
                for r in file_replacements
            )
            first = file_replacements[0]
            active_pointers.append(
                {
                    "pointer_file": str(resolved_fp),
                    "pointer_type": "pure_path_file" if is_pure else "structured_config",
                    "target_id": first["target_id"],
                    "matched_old_path": first["old_path"],
                    "proposed_new_path": first["new_path"],
                    "replacements": file_replacements,
                    "line_preview": " | ".join(preview_samples),
                }
            )
        elif history_only_hits:
            ignored_history.append(
                {
                    "file": str(resolved_fp),
                    "reason": "command_history_or_permission_rule",
                    "line_preview": history_only_hits[0],
                }
            )

    skip_walk_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv", "backups", "cache", "logs"}
    for sroot in scan_roots:
        if is_dir_link(sroot) or sroot.is_file():
            _inspect_entry(sroot)
            continue
        if not sroot.is_dir() or _is_inside_excluded(sroot):
            continue
        for cur_root, dirnames, filenames in os.walk(sroot, followlinks=False):
            cur_p = Path(cur_root)
            rel_depth = len(cur_p.relative_to(sroot).parts)
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                dp = cur_p / d
                if is_dir_link(dp):
                    _inspect_entry(dp)
                    continue
                if d in skip_walk_dirs or rel_depth >= 3 or _is_inside_excluded(dp):
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs
            for fn in sorted(filenames):
                _inspect_entry(cur_p / fn)

    # 检测已存在的伴生隐藏目录（如 ~/.<tool> 已在主机上激活）中缺失的标准全局指针文件（如 ~/.<tool>/repo）
    companion_missing_pointers: list[dict[str, Any]] = []
    for decl in declared_pointers:
        pfile: Path = decl["file_path"]
        dot_dir: Path = decl["dot_dir"]
        sid = decl.get("suite_id")
        if dot_dir.is_dir() and not pfile.exists() and not is_dir_link(pfile) and sid and sid in suite_repos:
            target_repo = suite_repos[sid]
            companion_missing_pointers.append(
                {
                    "pointer_file": str(pfile),
                    "pointer_type": "companion_missing_pointer",
                    "target_id": f"suite:{sid}",
                    "matched_old_path": None,
                    "proposed_new_path": target_repo,
                    "replacements": [],
                    "declared_by": decl["owners"][:5],
                    "line_preview": f"<missing_companion_pointer> -> {target_repo}",
                }
            )

    return {
        "scanned_roots": [str(p) for p in scan_roots],
        "discovered_companion_dirs": {str(k): v for k, v in comp_dirs.items() if k.exists()},
        "active_pointers": active_pointers,
        "companion_missing_pointers": companion_missing_pointers,
        "ignored_history_mentions": ignored_history,
    }


def _rewrite_text_with_path_replacements(text: str, replacements: list[dict[str, Any]]) -> tuple[str, int]:
    """在保持原文件格式/转义风格（Windows 原生反斜杠、JSON 双反斜杠、POSIX 正斜杠）的前提下精确替换旧路径。"""
    updated = text
    total_subs = 0
    ordered = sorted(
        [r for r in replacements if r.get("old_path") and r.get("new_path")],
        key=lambda r: -len(str(r["old_path"])),
    )
    for rep in ordered:
        old_p = Path(rep["old_path"]).resolve()
        new_p = Path(rep["new_path"]).resolve()
        pairs = [
            (str(old_p).replace("\\", "\\\\"), str(new_p).replace("\\", "\\\\")),
            (old_p.as_posix(), new_p.as_posix()),
            (str(old_p), str(new_p)),
        ]
        seen_old: set[str] = set()
        for old_s, new_s in pairs:
            if not old_s or old_s in seen_old or old_s == new_s:
                continue
            seen_old.add(old_s)
            pat = _build_path_boundary_regex(old_s)
            updated, cnt = pat.subn(lambda _m, repl=new_s: repl, updated)
            total_subs += cnt
    return updated, total_subs


def apply_external_pointer_updates(
    pointer_items: list[dict[str, Any]],
    backup_root: Path,
    protected_entries: frozenset[str],
) -> list[dict[str, Any]]:
    """在字节级备份保护下原子更新外部路径指针文件/软链，输出可写入 transaction.json 的回滚凭据。"""
    pointers_bdir = backup_root / "pointers"
    applied: list[dict[str, Any]] = []

    for idx, pitem in enumerate(pointer_items):
        p_path = Path(pitem["pointer_file"])
        ptype = pitem.get("pointer_type", "structured_config")

        if ptype == "dir_link":
            prop = pitem.get("proposed_new_path")
            if not prop or not is_dir_link(p_path):
                continue
            new_tgt = Path(prop).resolve()
            if not new_tgt.is_dir():
                continue
            old_tgt = str(read_link_target(p_path))
            if Path(old_tgt).resolve() == new_tgt:
                continue
            remove_dir_link(p_path, protected_entries)
            mode = create_dir_link(new_tgt, p_path)
            applied.append(
                {
                    "pointer_file": str(p_path),
                    "pointer_type": "dir_link",
                    "created_new": False,
                    "backup_path": None,
                    "old_target": old_tgt,
                    "new_target": str(new_tgt),
                    "link_mode": mode,
                }
            )
            continue

        if ptype == "companion_missing_pointer":
            prop = pitem.get("proposed_new_path")
            if not prop or not p_path.parent.is_dir() or p_path.exists():
                continue
            new_tgt_str = str(Path(prop).resolve())
            atomic_write_text(p_path, new_tgt_str + "\n")
            applied.append(
                {
                    "pointer_file": str(p_path),
                    "pointer_type": "companion_missing_pointer",
                    "created_new": True,
                    "backup_path": None,
                    "new_target": new_tgt_str,
                }
            )
            continue

        if not p_path.is_file():
            continue
        reps = [r for r in pitem.get("replacements", []) if r.get("new_path")]
        if not reps and pitem.get("matched_old_path") and pitem.get("proposed_new_path"):
            reps = [{"old_path": pitem["matched_old_path"], "new_path": pitem["proposed_new_path"]}]
        if not reps:
            continue

        raw_bytes = p_path.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        text = raw_bytes.decode("utf-8-sig" if has_bom else "utf-8", errors="replace")
        updated_text, sub_cnt = _rewrite_text_with_path_replacements(text, reps)
        if sub_cnt == 0 or updated_text == text:
            continue

        if p_path.suffix.lower() == ".json":
            try:
                json.loads(updated_text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"外部 JSON 指针文件 '{p_path}' 路径替换后校验未通过，已中止写入: {exc}") from exc

        pointers_bdir.mkdir(parents=True, exist_ok=True)
        b_file = pointers_bdir / f"{idx:03d}__{p_path.name}"
        b_file.write_bytes(raw_bytes)

        out_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + updated_text.encode("utf-8")
        tmp_p = p_path.parent / f".{p_path.name}.sb_tmp"
        tmp_p.write_bytes(out_bytes)
        os.replace(tmp_p, p_path)

        applied.append(
            {
                "pointer_file": str(p_path),
                "pointer_type": ptype,
                "created_new": False,
                "backup_path": str(b_file),
                "replacements": reps,
            }
        )

    return applied


def restore_external_pointers(
    pointer_records: list[dict[str, Any]],
    protected_entries: frozenset[str],
) -> int:
    """回滚外部路径指针文件与外部软链至迁移前字节级原貌。"""
    restored = 0
    for rec in reversed(pointer_records):
        p_path = Path(rec["pointer_file"])
        ptype = rec.get("pointer_type")
        if ptype == "dir_link":
            old_tgt = Path(rec["old_target"]) if rec.get("old_target") else None
            if is_dir_link(p_path):
                remove_dir_link(p_path, protected_entries)
            if old_tgt and old_tgt.is_dir() and not p_path.exists():
                create_dir_link(old_tgt, p_path)
                restored += 1
        elif rec.get("created_new"):
            if p_path.is_file():
                p_path.unlink()
                restored += 1
        elif rec.get("backup_path"):
            b_file = Path(rec["backup_path"])
            if b_file.is_file():
                p_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_p = p_path.parent / f".{p_path.name}.sb_restore_tmp"
                tmp_p.write_bytes(b_file.read_bytes())
                os.replace(tmp_p, p_path)
                restored += 1
    return restored


# ─── 存量盘点、计划生成与双向互转主流程 ────────────────────────────────────────


def discover_host_inventory(
    cp: ControlPlane,
    agent_csv: str | None = None,
    probe_remote: bool = False,
    extra_scan_paths: list[Path] | None = None,
) -> dict[str, Any]:
    """全量只读扫描本机受管 Agent 目录：区分原生/第三方/自研技能，聚类同源套件与关联家族，并发现外部路径指针。"""
    targets_all, _, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, agent_csv, cp)
    taxonomy = Taxonomy.load(cp)

    host_builtins: list[dict[str, str]] = []
    butler_mounted: list[dict[str, str]] = []
    nested_suite_repos: list[dict[str, Any]] = []
    shared_asset_dirs: list[dict[str, str]] = []
    flat_skills: list[dict[str, Any]] = []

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
            if entry.name in cp.protected_entries:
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
            if entry.name in cp.protected_entries:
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
            remote_cand_url: str | None = None
            remote_cand_desc: str = ""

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
                remote_cand = probe_github_remote_candidate(cname, fm["description"])
                if remote_cand and remote_cand.get("url"):
                    remote_cand_url = remote_cand["url"]
                    remote_cand_desc = remote_cand.get("remote_description", "")
                    if remote_cand.get("aligned"):
                        repo_url = remote_cand_url
                        provenance_source = "github_remote_name_and_desc_match"
                        confidence = "candidate_remote"
                    else:
                        # 仅名字撞车但描述/语种缺乏重合：不盲目自动绑定，留给 Agent 与用户核验正文防张冠李戴
                        provenance_source = "github_remote_name_only_unverified"
                        confidence = "candidate_remote_unverified"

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
                    "remote_candidate_url": remote_cand_url,
                    "remote_candidate_description": remote_cand_desc,
                    "matched_monorepo": parent_monorepo,
                    "drifted_from_monorepo": drifted_from_monorepo,
                    "sibling_shared_refs": clues["sibling_shared_refs"],
                    "has_codex_scaffold": clues["has_codex_scaffold"],
                    "ctime_bucket": int(entry.stat().st_ctime) // 3600,
                    "description": fm["description"][:160],
                    "suggested_category": suggest_taxonomy_category(taxonomy, cname, fm["description"]),
                }
            )

    # 第三遍：四维关联图分析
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
            same_repo = bool(
                unique_by_name[a]["repo_url"] and unique_by_name[a]["repo_url"] == unique_by_name[b]["repo_url"]
            )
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

    # 第四遍：外部路径指针与伴生配置扫描（检测引用了受管扫描区整仓或平铺技能的外部文件/软链）
    disc_mappings: list[dict[str, Any]] = []
    disc_skill_sources: list[tuple[str, Path, str | None]] = []
    co_repo_lookup = {c["repo_url"]: c["recommended_suite_id"] for c in co_repo_suites}

    for nrepo in nested_suite_repos:
        sid = co_repo_lookup.get(nrepo.get("repo_url") or "") or re.sub(
            r"[^a-z0-9_-]+", "-", nrepo["folder_name"].lower()
        ).strip("-")
        disc_mappings.append(
            {
                "old_path": nrepo["path"],
                "new_path": str((cp.sources_dir / sid / "repo").resolve()),
                "kind": "monorepo",
                "id": f"suite:{sid}",
                "suite_id": sid,
            }
        )
        disc_skill_sources.append((f"suite:{sid}", Path(nrepo["path"]), sid))

    for fitem in flat_skills:
        sid = co_repo_lookup.get(fitem.get("repo_url") or "")
        if sid:
            proposed = str((cp.suites_dir / sid / fitem["canonical_name"]).resolve())
        else:
            cat_parts = [p for p in fitem["suggested_category"].split("/") if p]
            proposed = str(cp.vault_dir.joinpath(*cat_parts, fitem["canonical_name"]).resolve())
        disc_mappings.append(
            {
                "old_path": fitem["path"],
                "new_path": proposed,
                "kind": "skill",
                "id": fitem["canonical_name"],
                "suite_id": sid,
            }
        )
        disc_skill_sources.append((fitem["canonical_name"], Path(fitem["path"]), sid))

    pointer_report = scan_external_pointers(
        cp,
        disc_mappings,
        disc_skill_sources,
        suite_canonical_repos={},
        extra_scan_paths=extra_scan_paths,
        protected_agent_dirs=list(targets_all.values()),
    )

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
            "external_pointers_count": len(pointer_report["active_pointers"]),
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
        "external_pointers": pointer_report,
        "flat_skills": flat_skills,
    }


def _recompute_plan_external_pointers(
    cp: ControlPlane,
    plan: dict[str, Any],
    raw_pointers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """根据计划中最终确定的套件 ID（兼容 --rename-suite）与单技能三级分类（兼容 --set-category），动态校准外部指针的新目标路径。"""
    old_to_new: dict[str, tuple[str, str]] = {}
    for st in plan.get("suites", []):
        sid = st["suite_id"]
        if st.get("monorepo_source_path"):
            mp = str(Path(st["monorepo_source_path"]).resolve())
            old_to_new[mp.lower() if os.name == "nt" else mp] = (
                str((cp.sources_dir / sid / "repo").resolve()),
                f"suite:{sid}",
            )
        for fitem in st.get("flattened_dirs_to_absorb", []):
            fp = str(Path(fitem["path"]).resolve())
            old_to_new[fp.lower() if os.name == "nt" else fp] = (
                str((cp.suites_dir / sid / fitem["folder_name"]).resolve()),
                f"{sid}/{fitem['folder_name']}",
            )

    for sk in plan.get("standalone_skills", []):
        sp = str(Path(sk["source_path"]).resolve())
        cat_parts = [p for p in sk["category"].split("/") if p]
        old_to_new[sp.lower() if os.name == "nt" else sp] = (
            str(cp.vault_dir.joinpath(*cat_parts, sk["skill_id"]).resolve()),
            sk["skill_id"],
        )

    calibrated: list[dict[str, Any]] = []
    for pitem in raw_pointers:
        new_item = dict(pitem)
        if pitem.get("pointer_type") == "dir_link":
            old_t = Path(pitem["matched_old_path"]).resolve()
            matched_new = None
            matched_id = pitem.get("target_id", "")
            for k_old, (v_new, v_id) in sorted(old_to_new.items(), key=lambda x: -len(x[0])):
                cand_base = Path(k_old)
                try:
                    rel = old_t.relative_to(cand_base) if os.name != "nt" else Path(
                        os.path.relpath(str(old_t), str(cand_base))
                    )
                    if not str(rel).startswith(".."):
                        matched_new = str((Path(v_new) / rel).resolve())
                        matched_id = v_id
                        break
                except ValueError:
                    continue
            if matched_new:
                new_item["proposed_new_path"] = matched_new
                new_item["target_id"] = matched_id
                new_item["replacements"] = [{"old_path": str(old_t), "new_path": matched_new, "target_id": matched_id}]
            calibrated.append(new_item)
        else:
            upd_reps = []
            for rep in pitem.get("replacements", []):
                rk = str(Path(rep["old_path"]).resolve())
                lookup = rk.lower() if os.name == "nt" else rk
                if lookup in old_to_new:
                    v_new, v_id = old_to_new[lookup]
                    upd_reps.append({**rep, "new_path": v_new, "target_id": v_id})
                else:
                    upd_reps.append(rep)
            if upd_reps:
                new_item["replacements"] = upd_reps
                new_item["proposed_new_path"] = upd_reps[0].get("new_path")
                new_item["target_id"] = upd_reps[0].get("target_id", "")
            calibrated.append(new_item)
    return calibrated


def build_migration_plan(cp: ControlPlane, inv: dict[str, Any]) -> dict[str, Any]:
    """根据只读探测清单自动生成可人工审阅编辑的“扁平化 -> 组织化”无损转换蓝图（含外部指针同步清单）。"""
    co_repo_map: dict[str, str] = {
        c["repo_url"]: c["recommended_suite_id"] for c in inv["co_repo_suite_clusters"]
    }
    nested_by_url: dict[str, dict[str, Any]] = {
        r["repo_url"]: r for r in inv["nested_suite_repos"] if r.get("repo_url")
    }

    suites_plan: dict[str, dict[str, Any]] = {}
    standalone_plan: dict[str, dict[str, Any]] = {}
    dedup_redundant_flat_paths: list[dict[str, str]] = []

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
            "entrypoints": [],
            "flattened_dirs_to_absorb": [],
            "shared_dirs_to_absorb": [],
        }

    shared_lookup = {s["folder_name"]: s["path"] for s in inv["shared_asset_dirs"]}

    for item in inv["flat_skills"]:
        cname = item["canonical_name"]
        r_url = item.get("repo_url")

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
                    "entrypoints": [],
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
            "source_type": "local_authored"
            if (item["origin_kind"] == "local_authored" and not resolved_ref.startswith("http"))
            else "external_git",
            "source_ref": resolved_ref,
            "remote_candidate_url": item.get("remote_candidate_url"),
            "remote_candidate_description": item.get("remote_candidate_description", ""),
            "category": item["suggested_category"],
            "residency": init_res,
            "residency_reason": init_reason,
            "tags": [],
        }

    plan_obj: dict[str, Any] = {
        "schema_version": "1.1",
        "generated_at": utc_now_iso(),
        "scanned_agents": inv["scanned_agents"],
        "readonly_host_builtins_preserved": len(inv["host_builtins_readonly"]),
        "suites": list(suites_plan.values()),
        "standalone_skills": list(standalone_plan.values()),
        "redundant_paths_to_backup_only": dedup_redundant_flat_paths,
        "related_skill_families_hint": inv["related_skill_families"],
        "external_pointers_to_update": [],
    }
    raw_ptrs = inv.get("external_pointers", {}).get("active_pointers", [])
    plan_obj["external_pointers_to_update"] = _recompute_plan_external_pointers(cp, plan_obj, raw_ptrs)
    return plan_obj


def _backup_and_remove_flat_entry(
    src_path: Path,
    backup_root: Path,
    agent_name: str,
    protected_entries: frozenset[str],
    canonical_new_path: str | None = None,
    suite_id: str | None = None,
) -> dict[str, Any]:
    """将原平铺目录或链接安全移入事务备份区（绝不直接物理销毁），并记录精确元数据供回滚与外部指针追认。"""
    rel_slot = f"{agent_name}__{src_path.name}"
    b_dest = backup_root / "entries" / rel_slot
    b_dest.parent.mkdir(parents=True, exist_ok=True)

    was_link = is_dir_link(src_path)
    link_target = str(read_link_target(src_path)) if was_link else None
    thash = compute_tree_hash(src_path) if src_path.is_dir() else None

    if was_link:
        remove_dir_link(src_path, protected_entries)
    elif src_path.exists():
        shutil.move(str(src_path), str(b_dest))

    return {
        "agent": agent_name,
        "original_path": str(src_path),
        "backup_path": None if was_link else str(b_dest),
        "was_link": was_link,
        "link_target": link_target,
        "tree_hash": thash,
        "canonical_new_path": canonical_new_path,
        "suite_id": suite_id,
    }


def cmd_discover(cp: ControlPlane, args: argparse.Namespace) -> None:
    extra_paths = [Path(p).expanduser().resolve() for p in (args.scan_path or [])]
    inv = discover_host_inventory(cp, args.agents, args.probe_remote, extra_paths)
    if args.out:
        out_p = Path(args.out).expanduser().resolve()
        atomic_write_json(out_p, inv)
    emit_output(inv if args.full else {k: v for k, v in inv.items() if k != "flat_skills"}, args.json)


def cmd_update_plan(cp: ControlPlane, args: argparse.Namespace) -> None:
    """确定性修订迁移计划 JSON（分类校准、常驻设定、仓库链接补录、相似簇消歧、自研组套与外部指针重算），杜绝手拼 JSON。"""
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
        if sid in suites_by_id:
            suites_by_id[sid]["default_category"] = valid_cat
            changes.append(f"suite_default_category:{sid}->{valid_cat}")
        else:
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

    for expr in args.set_suite_entrypoints or []:
        st_id, eps_csv = [x.strip() for x in expr.split("=", 1)]
        if st_id not in suites_by_id:
            raise KeyError(f"未找到套件 '{st_id}'")
        eps = [e.strip() for e in eps_csv.split(",") if e.strip()]
        suites_by_id[st_id]["entrypoints"] = eps
        changes.append(f"suite_entrypoints:{st_id}->{eps}")

    for spec in args.form_suite or []:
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
            "entrypoints": [],
            "flattened_dirs_to_absorb": absorbed,
            "shared_dirs_to_absorb": [],
        }
        changes.append(f"formed_suite:{st_id}({len(absorbed)} skills)")

    for ex_id in args.exclude_skill or []:
        ex_id = ex_id.strip()
        if ex_id in standalone_by_id:
            standalone_by_id.pop(ex_id)
            changes.append(f"excluded:{ex_id}")

    excluded_ptrs = {str(Path(p).expanduser().resolve()) for p in (args.exclude_pointer or [])}
    if excluded_ptrs:
        plan["external_pointers_to_update"] = [
            p
            for p in plan.get("external_pointers_to_update", [])
            if str(Path(p["pointer_file"]).resolve()) not in excluded_ptrs
        ]
        changes.append(f"excluded_pointers:{len(excluded_ptrs)}")

    plan["suites"] = list(suites_by_id.values())
    plan["standalone_skills"] = list(standalone_by_id.values())
    plan["external_pointers_to_update"] = _recompute_plan_external_pointers(
        cp, plan, plan.get("external_pointers_to_update", [])
    )
    plan["updated_at"] = utc_now_iso()
    atomic_write_json(plan_file, plan)
    emit_output({"status": "plan_updated", "plan_file": str(plan_file), "changes": changes}, args.json)


def cmd_generate_plan(cp: ControlPlane, args: argparse.Namespace) -> None:
    extra_paths = [Path(p).expanduser().resolve() for p in (args.scan_path or [])]
    inv = discover_host_inventory(cp, args.agents, args.probe_remote, extra_paths)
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
            "external_pointers_to_update_count": len(plan["external_pointers_to_update"]),
            "readonly_builtins_untouched": plan["readonly_host_builtins_preserved"],
        },
        args.json,
    )


def cmd_organize(cp: ControlPlane, args: argparse.Namespace) -> None:
    """正向转换（扁平化 -> 组织化）：在事务备份保护下迁入 vault/、留存规范伴生仓树 sources/<suite>/repo 并原子更新外部指针。"""
    extra_paths = [Path(p).expanduser().resolve() for p in (args.scan_path or [])]
    if args.plan:
        plan = load_json(Path(args.plan).expanduser().resolve())
        plan["external_pointers_to_update"] = _recompute_plan_external_pointers(
            cp, plan, plan.get("external_pointers_to_update", [])
        )
    else:
        inv = discover_host_inventory(cp, args.agents, False, extra_paths)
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

    planned_pointers = [] if args.skip_pointers else plan.get("external_pointers_to_update", [])

    preview = {
        "direction": "flat_to_organized",
        "control_plane": str(cp.root),
        "suites_to_organize": [s["suite_id"] for s in plan.get("suites", [])],
        "standalone_skills_count": len(plan.get("standalone_skills", [])),
        "affected_flat_paths_count": len(affected_flat_paths),
        "affected_flat_paths_sample": affected_flat_paths[:20],
        "external_pointers_to_update_count": len(planned_pointers),
        "external_pointers_to_update": planned_pointers,
        "readonly_builtins_preserved": plan.get("readonly_host_builtins_preserved", 0),
    }

    if args.dry_run or not args.confirm:
        emit_output(
            {
                "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                "warning": "批量将扁平化目录转换为组织化控制面属于高危结构变更！原文件与外部指针文件均将移入 backups/ 事务包可一键回滚，确认后请加 --confirm 执行。",
                **preview,
            },
            args.json,
        )
        if not args.dry_run and not args.confirm:
            sys.exit(2)
        return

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
    suite_canonical_repos: dict[str, str] = {}

    # 第一步：导入并收敛所有成套技能集（Suite）
    for st in plan.get("suites", []):
        sid = st["suite_id"]
        suite_root = cp.suites_dir / sid
        suite_root.mkdir(parents=True, exist_ok=True)
        default_cat = "/".join(taxonomy.validate(st["default_category"]))
        shared_names: list[str] = []
        suite_member_ids: list[str] = []

        for sh_raw in st.get("shared_dirs_to_absorb", []):
            sh_p = Path(sh_raw)
            if sh_p.is_dir():
                copy_clean_skill_tree(sh_p, suite_root / sh_p.name)
                if sh_p.name not in shared_names:
                    shared_names.append(sh_p.name)

        mono_raw = st.get("monorepo_source_path")
        mono_p = Path(mono_raw) if mono_raw else None
        unindexed_vars: list[str] = []
        canonical_repo_logical: str | None = None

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
                suite_member_ids.append(final_id)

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
            backed_up_records.append(
                _backup_and_remove_flat_entry(
                    fp,
                    backup_root,
                    fitem["agent"],
                    cp.protected_entries,
                    canonical_new_path=str(cp.resolve_path(v_logical)),
                    suite_id=sid,
                )
            )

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
                    suite_member_ids.append(final_id)

            # 在 sources/<sid>/repo 中持久化完整纯净整仓结构（含 tools/、skills/、mcp-servers/ 等运行时脚本），供外部指针永久稳定寻址
            suite_repo_dst = cp.sources_dir / sid / "repo"
            suite_repo_dst.parent.mkdir(parents=True, exist_ok=True)
            copy_clean_skill_tree(mono_p, suite_repo_dst)
            canonical_repo_logical = cp.to_logical_path(suite_repo_dst)
            suite_canonical_repos[sid] = str(suite_repo_dst.resolve())

            if unindexed_vars:
                for vr in unindexed_vars:
                    v_src = mono_p / vr
                    if v_src.is_dir():
                        copy_clean_skill_tree(v_src, cp.sources_dir / sid / vr.replace("/", "__"))

            backed_up_records.append(
                _backup_and_remove_flat_entry(
                    mono_p,
                    backup_root,
                    "monorepo",
                    cp.protected_entries,
                    canonical_new_path=str(suite_repo_dst.resolve()),
                    suite_id=sid,
                )
            )

        for sh_raw in st.get("shared_dirs_to_absorb", []):
            sh_p = Path(sh_raw)
            if sh_p.exists() or is_dir_link(sh_p):
                backed_up_records.append(
                    _backup_and_remove_flat_entry(
                        sh_p,
                        backup_root,
                        "shared",
                        cp.protected_entries,
                        canonical_new_path=str((suite_root / sh_p.name).resolve()),
                        suite_id=sid,
                    )
                )

        resolved_eps = st.get("entrypoints") or infer_suite_entrypoints(suite_member_ids)
        reg["suites"][sid] = {
            "title": st.get("title") or sid,
            "source_type": "external_git" if st.get("repo_url") else "local_authored",
            "source_ref": st.get("repo_url") or sid,
            "description": f"由本机存量套件聚合纳管（来源: {st.get('repo_url') or sid}）",
            "vault_root": cp.to_logical_path(suite_root),
            "primary_variant": st.get("primary_variant", "skills"),
            "unindexed_variants": unindexed_vars,
            "agent_variants": {},
            "sources_backup_path": cp.to_logical_path(cp.sources_dir / sid)
            if (unindexed_vars or canonical_repo_logical)
            else None,
            "canonical_repo_path": canonical_repo_logical,
            "shared_dirs": shared_names,
            "entrypoints": resolved_eps,
            "preserve_native_taxonomy": True,
            "installed_at": now,
        }

    # 第二步：导入所有独立单技能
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
        backed_up_records.append(
            _backup_and_remove_flat_entry(
                sp,
                backup_root,
                sk["agent"],
                cp.protected_entries,
                canonical_new_path=str(dest_dir.resolve()),
            )
        )

    # 第三步：将跨 Agent 重复拷贝与单技能外层冗余仓安全移入事务备份区
    for red in plan.get("redundant_paths_to_backup_only", []):
        rp = Path(red["path"])
        if rp.exists() or is_dir_link(rp):
            backed_up_records.append(_backup_and_remove_flat_entry(rp, backup_root, red["agent"], cp.protected_entries))

    # 第四步：在备份保护下同步更新外部路径指针文件（含已激活伴生目录中缺失的标准全局指针文件）
    updated_pointers: list[dict[str, Any]] = []
    if not args.skip_pointers:
        vaulted_sources = [
            (
                f"suite:{ent['suite_id']}" if ent.get("suite_id") else sid,
                cp.resolve_path(ent["vault_path"]),
                ent.get("suite_id"),
            )
            for sid, ent in reg["skills"].items()
            if ent.get("status") != "archived"
        ]
        _, decl_ptrs = extract_skill_declared_dot_paths(vaulted_sources)
        companion_to_create: list[dict[str, Any]] = []
        already_planned_files = {str(Path(p["pointer_file"]).resolve()) for p in planned_pointers}
        for decl in decl_ptrs:
            pfile = decl["file_path"]
            dot_dir = decl["dot_dir"]
            sid = decl.get("suite_id")
            if (
                dot_dir.is_dir()
                and not pfile.exists()
                and str(pfile) not in already_planned_files
                and sid
                and sid in suite_canonical_repos
            ):
                companion_to_create.append(
                    {
                        "pointer_file": str(pfile),
                        "pointer_type": "companion_missing_pointer",
                        "proposed_new_path": suite_canonical_repos[sid],
                    }
                )
        updated_pointers = apply_external_pointer_updates(
            [*planned_pointers, *companion_to_create],
            backup_root,
            cp.protected_entries,
        )

    atomic_write_json(cp.registry_path, reg)
    rebuild_derived_views(cp)

    # 第五步：在目标 Agent 目录挂载唯一管家入口 skill-butler 并同步常驻技能软链
    targets_all, profiles, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, args.agents, cp)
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
        "updated_external_pointers": updated_pointers,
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
            "updated_external_pointers_count": len(updated_pointers),
            "updated_external_pointers": [p["pointer_file"] for p in updated_pointers],
            "mounted_butler_links": mounted_butler_links,
        },
        args.json,
    )


def cmd_reconcile_pointers(cp: ControlPlane, args: argparse.Namespace) -> None:
    """独立外部指针巡检与校准：适用于已完成组织化迁移的控制面，自动补齐伴生 sources/<suite>/repo 并同步外部指针文件。"""
    reg = load_registry(cp)
    targets_all, _, _ = load_agents_state(cp)
    extra_paths = [Path(p).expanduser().resolve() for p in (args.scan_path or [])]

    backups_dir = cp.root / "backups"
    tx_files = (
        sorted(d / "transaction.json" for d in backups_dir.iterdir() if d.is_dir() and (d / "transaction.json").is_file())
        if backups_dir.is_dir()
        else []
    )
    latest_tx_file = tx_files[-1] if tx_files else None

    # 建立套件 URL / 技能集合索引，以便把旧版迁移事务中的 monorepo 备份精准关联回对应 suite_id（即使套件曾被重命名）
    suite_by_norm_url: dict[str, str] = {}
    for sid, smeta in reg["suites"].items():
        ukey = _normalize_repo_url_key(smeta.get("source_ref"))
        if ukey:
            suite_by_norm_url[ukey] = sid

    suite_canonical_repos: dict[str, str] = {}
    for sid, smeta in reg["suites"].items():
        if smeta.get("canonical_repo_path"):
            rp = cp.resolve_path(smeta["canonical_repo_path"])
            if rp.is_dir():
                suite_canonical_repos[sid] = str(rp)
                continue
        cand_rp = (cp.sources_dir / sid / "repo").resolve()
        if cand_rp.is_dir():
            suite_canonical_repos[sid] = str(cand_rp)

    monorepos_to_materialize: list[dict[str, str]] = []
    path_mappings: list[dict[str, Any]] = []

    for txf in tx_files:
        tx_data = load_json(txf, default={})
        for bent in tx_data.get("backed_up_entries", []):
            orig_p = bent.get("original_path")
            if not orig_p:
                continue
            b_path = Path(bent["backup_path"]) if bent.get("backup_path") else None

            if bent.get("canonical_new_path") and Path(bent["canonical_new_path"]).exists():
                path_mappings.append(
                    {
                        "old_path": orig_p,
                        "new_path": bent["canonical_new_path"],
                        "kind": "monorepo" if bent.get("agent") == "monorepo" else "skill",
                        "id": bent.get("suite_id") or Path(orig_p).name,
                        "suite_id": bent.get("suite_id"),
                    }
                )
                continue

            if bent.get("agent") == "monorepo":
                matched_sid = bent.get("suite_id")
                if not matched_sid and b_path and b_path.is_dir():
                    b_url = _normalize_repo_url_key(read_git_origin_url(b_path))
                    if b_url and b_url in suite_by_norm_url:
                        matched_sid = suite_by_norm_url[b_url]
                if not matched_sid:
                    slug = re.sub(r"[^a-z0-9_-]+", "-", Path(orig_p).name.lower()).strip("-")
                    if slug in reg["suites"]:
                        matched_sid = slug

                if matched_sid and matched_sid in reg["suites"]:
                    target_repo_dir = (cp.sources_dir / matched_sid / "repo").resolve()
                    suite_canonical_repos[matched_sid] = str(target_repo_dir)
                    if not target_repo_dir.is_dir() and b_path and b_path.is_dir():
                        monorepos_to_materialize.append(
                            {
                                "suite_id": matched_sid,
                                "from_backup": str(b_path),
                                "to_sources_repo": str(target_repo_dir),
                            }
                        )
                    path_mappings.append(
                        {
                            "old_path": orig_p,
                            "new_path": str(target_repo_dir),
                            "kind": "monorepo",
                            "id": f"suite:{matched_sid}",
                            "suite_id": matched_sid,
                        }
                    )
                continue

            sk_name = Path(orig_p).name
            if sk_name in reg["skills"] and reg["skills"][sk_name].get("status") != "archived":
                ent = reg["skills"][sk_name]
                path_mappings.append(
                    {
                        "old_path": orig_p,
                        "new_path": str(cp.resolve_path(ent["vault_path"])),
                        "kind": "skill",
                        "id": sk_name,
                        "suite_id": ent.get("suite_id"),
                    }
                )

    vaulted_sources = [
        (
            f"suite:{ent['suite_id']}" if ent.get("suite_id") else sid,
            cp.resolve_path(ent["vault_path"]),
            ent.get("suite_id"),
        )
        for sid, ent in reg["skills"].items()
        if ent.get("status") != "archived"
    ]

    scan_res = scan_external_pointers(
        cp,
        path_mappings,
        vaulted_sources,
        suite_canonical_repos=suite_canonical_repos,
        extra_scan_paths=extra_paths,
        protected_agent_dirs=list(targets_all.values()),
    )

    all_to_apply = [*scan_res["active_pointers"], *scan_res["companion_missing_pointers"]]
    needs_work = bool(all_to_apply or monorepos_to_materialize)

    if args.dry_run or not args.confirm:
        status_label = "dry_run_preview" if args.dry_run else ("clean" if not needs_work else "confirmation_required")
        emit_output(
            {
                "status": status_label,
                "monorepos_to_materialize_in_sources": monorepos_to_materialize,
                "active_pointers_to_update": scan_res["active_pointers"],
                "companion_missing_pointers_to_create": scan_res["companion_missing_pointers"],
                "ignored_history_mentions": scan_res["ignored_history_mentions"],
                "discovered_companion_dirs": scan_res["discovered_companion_dirs"],
            },
            args.json,
        )
        if not args.dry_run and not args.confirm and needs_work:
            sys.exit(2)
        return

    reg_changed = False
    for m_item in monorepos_to_materialize:
        src_b = Path(m_item["from_backup"])
        dst_r = Path(m_item["to_sources_repo"])
        dst_r.parent.mkdir(parents=True, exist_ok=True)
        copy_clean_skill_tree(src_b, dst_r)
        sid = m_item["suite_id"]
        reg["suites"][sid]["canonical_repo_path"] = cp.to_logical_path(dst_r)
        reg["suites"][sid]["sources_backup_path"] = cp.to_logical_path(dst_r.parent)
        reg_changed = True

    if latest_tx_file:
        backup_target_dir = latest_tx_file.parent
    else:
        now_tag = re.sub(r"[^0-9]", "", utc_now_iso())
        backup_target_dir = cp.root / "backups" / f"tx-pointers-{now_tag}"
        backup_target_dir.mkdir(parents=True, exist_ok=True)

    applied = apply_external_pointer_updates(all_to_apply, backup_target_dir, cp.protected_entries)

    if applied:
        if latest_tx_file:
            tx_obj = load_json(latest_tx_file)
            tx_obj.setdefault("updated_external_pointers", []).extend(applied)
            atomic_write_json(latest_tx_file, tx_obj)
        else:
            atomic_write_json(
                backup_target_dir / "transaction.json",
                {
                    "tx_id": backup_target_dir.name,
                    "created_at": utc_now_iso(),
                    "mounted_butler_links": [],
                    "synced_skill_links": [],
                    "backed_up_entries": [],
                    "updated_external_pointers": applied,
                },
            )

    if reg_changed:
        atomic_write_json(cp.registry_path, reg)
        rebuild_derived_views(cp)

    emit_output(
        {
            "status": "pointers_reconciled",
            "materialized_sources_repos": [m["to_sources_repo"] for m in monorepos_to_materialize],
            "updated_pointers_count": len(applied),
            "updated_pointers": applied,
        },
        args.json,
    )


def cmd_flatten(cp: ControlPlane, args: argparse.Namespace) -> None:
    """逆向转换（组织化 -> 扁平化）：将全部或指定范围的组织化技能导出还原为传统 Agent 扁平目录（自动补齐套件共享依赖目录）。"""
    reg = load_registry(cp)
    targets_all, _, is_custom = load_agents_state(cp)
    targets = select_agents(targets_all, is_custom, args.agents, cp)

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
            if sid in cp.protected_entries:
                continue
            dest = ag_dir / sid
            if dest.exists() and not is_dir_link(dest):
                raise FileExistsError(f"扁平化冲突拦截：'{dest}' 已存在非软链真实物理目录，拒绝静默覆盖！")
            planned_ops.append({"agent": ag_name, "skill_id": sid, "dest": str(dest), "mode": args.mode})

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
                remove_dir_link(dest, cp.protected_entries)
                entry["mounted_agents"] = sorted(set(entry.get("mounted_agents", [])) - {ag_name})
            if args.mode == "copy":
                copy_clean_skill_tree(src_dir, dest)
            else:
                create_dir_link(src_dir, dest)
            executed.append(str(dest))

        if args.unmount_butler:
            b_link = ag_dir / BUTLER_ENTRY_NAME
            if is_dir_link(b_link):
                remove_dir_link(b_link, cp.protected_entries)

    for sh_src, sh_dst in shared_to_materialize:
        if is_dir_link(sh_dst):
            remove_dir_link(sh_dst, cp.protected_entries)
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
    """事务级原样回滚：根据 backups/<tx-id>/transaction.json 精确还原所有原始扁平目录、软链及外部路径指针文件。"""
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
    ext_pointers = tx.get("updated_external_pointers", [])

    if args.dry_run or not args.confirm:
        emit_output(
            {
                "status": "dry_run_preview" if args.dry_run else "confirmation_required",
                "tx_id": tx["tx_id"],
                "entries_to_restore_count": len(entries),
                "external_pointers_to_restore_count": len(ext_pointers),
                "external_pointers_to_restore": [p["pointer_file"] for p in ext_pointers],
                "butler_links_to_remove": tx.get("mounted_butler_links", []),
                "sample_restore_paths": [e["original_path"] for e in entries[:15]],
                "warning": "即将回滚组织化迁移事务并原样恢复所有原始扁平文件与外部路径指针，确认后请附加 --confirm 执行。",
            },
            args.json,
        )
        if not args.dry_run and not args.confirm:
            sys.exit(2)
        return

    targets_all, _, _ = load_agents_state(cp)
    for ag_dir in targets_all.values():
        if not ag_dir.is_dir():
            continue
        for child in list(ag_dir.iterdir()):
            if child.name in cp.protected_entries:
                continue
            if is_dir_link(child):
                tgt = read_link_target(child)
                try:
                    tgt.relative_to(cp.root)
                    remove_dir_link(child, cp.protected_entries)
                except ValueError:
                    if str(child) in tx.get("mounted_butler_links", []):
                        remove_dir_link(child, cp.protected_entries)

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

    restored_pointers = restore_external_pointers(ext_pointers, cp.protected_entries)

    emit_output(
        {
            "status": "rolled_back",
            "tx_id": tx["tx_id"],
            "restored_entries_count": restored_count,
            "restored_external_pointers_count": restored_pointers,
        },
        args.json,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Skill Butler 扁平存量探测溯源、外部指针治理与‘扁平化 <-> 组织化’双向转换器")
    parser.add_argument("--root", help="控制面根目录（默认读取 SKILL_BUTLER_HOME 或 ~/.skill-butler）")
    parser.add_argument("--json", action="store_true", help="以标准 JSON 输出")
    sub = parser.add_subparsers(dest="command", required=True)

    p_disc = sub.add_parser("discover", help="只读识别本机已安装扁平技能（区分原生/第三方/自研，推断仓库链接、关联簇与外部路径指针）")
    p_disc.add_argument("--agents", help="限定扫描的 Agent 列表（逗号分隔）")
    p_disc.add_argument("--probe-remote", action="store_true", help="对本地无仓库线索的技能可选查询 GitHub 公开搜索 API")
    p_disc.add_argument("--scan-path", action="append", help="额外追加的外部路径指针巡检目录或文件")
    p_disc.add_argument("--full", action="store_true", help="在终端完整展开每个单技能详情列表")
    p_disc.add_argument("--out", help="将完整探测报告保存至指定 JSON 文件路径")

    p_plan = sub.add_parser("generate-plan", help="基于探测与聚类结果生成可人工审阅修改的迁移计划 JSON（含外部指针同步映射）")
    p_plan.add_argument("--out", required=True, help="输出计划文件路径（如 migration_plan.json）")
    p_plan.add_argument("--agents", help="限定扫描的 Agent 列表")
    p_plan.add_argument("--probe-remote", action="store_true")
    p_plan.add_argument("--scan-path", action="append", help="额外追加的外部路径指针巡检目录或文件")

    p_upd = sub.add_parser("update-plan", help="通过确定性参数修订迁移计划 JSON（杜绝手工拼接大型 JSON）")
    p_upd.add_argument("--plan", required=True, help="待修订的迁移计划 JSON 路径")
    p_upd.add_argument("--set-category", action="append", help="'<skill_or_suite_id>=<L1/L2[/L3]>'")
    p_upd.add_argument("--set-residency", action="append", help="'<skill_id>=<on_demand|pinned|always_on[:reason]>'")
    p_upd.add_argument("--set-repo", action="append", help="'<skill_id>=<repo_url_or_local_authored>'")
    p_upd.add_argument("--set-cluster", action="append", help="'<skill_id>=<group>|<role>|<routing_hint>[|<superseded_by>]'")
    p_upd.add_argument("--set-suite-variant", action="append", help="'<suite_id>=<variant>'")
    p_upd.add_argument("--set-suite-entrypoints", action="append", help="'<suite_id>=<entry1,entry2>'")
    p_upd.add_argument("--rename-suite", action="append", help="'<old_suite_id>=<new_suite_id>'")
    p_upd.add_argument("--archive-on-import", action="append", help="导入时直接软删除归档至 archive/ 的废弃技能名")
    p_upd.add_argument("--form-suite", action="append", help="'<suite_id>:<标题>:<id1,id2,...>:<默认多级类目>'")
    p_upd.add_argument("--exclude-skill", action="append", help="从本次迁移计划中排除不予改动的技能 ID")
    p_upd.add_argument("--exclude-pointer", action="append", help="从本次迁移计划中排除不予改写的外部指针文件路径")

    p_org = sub.add_parser("organize", help="正向转换（扁平化 -> 组织化）：在事务备份保护下迁入 vault/、同步外部指针并切换按需挂载")
    p_org.add_argument("--plan", help="可选指定经人工审阅调整后的计划 JSON 文件")
    p_org.add_argument("--agents", help="目标 Agent 列表")
    p_org.add_argument("--scan-path", action="append", help="额外追加的外部路径指针巡检目录或文件")
    p_org.add_argument("--skip-pointers", action="store_true", help="跳过外部路径指针文件的自动更新")
    p_org.add_argument("--dry-run", action="store_true")
    p_org.add_argument("--confirm", action="store_true")

    p_ptr = sub.add_parser("reconcile-pointers", help="独立巡检并修复已组织化控制面的外部路径指针文件与伴生 sources/<suite>/repo 目录")
    p_ptr.add_argument("--scan-path", action="append", help="额外追加的外部路径指针巡检目录或文件")
    p_ptr.add_argument("--dry-run", action="store_true")
    p_ptr.add_argument("--confirm", action="store_true")

    p_flat = sub.add_parser("flatten", help="逆向转换（组织化 -> 扁平化）：将组织化技能还原导出为原生扁平目录形态")
    p_flat.add_argument("--scope", default="all", help="转换范围：all | suite:<id> | category:<prefix> | skills:a,b")
    p_flat.add_argument("--mode", default="copy", choices=["copy", "symlink"], help="copy=独立物理目录脱离管家；symlink=全量平铺软链")
    p_flat.add_argument("--agents", help="导出到的目标 Agent 列表")
    p_flat.add_argument("--unmount-butler", action="store_true", help="同时摘除 skill-butler 软链，完全切回无管家原生扁平模式")
    p_flat.add_argument("--dry-run", action="store_true")
    p_flat.add_argument("--confirm", action="store_true")

    p_rb = sub.add_parser("rollback", help="事务级一键原样回滚：将 organize 转换及外部路径指针精确还原回迁移前的历史现场")
    p_rb.add_argument("--tx", default="latest", help="事务 ID（默认 latest 最近一次）")
    p_rb.add_argument("--dry-run", action="store_true")
    p_rb.add_argument("--confirm", action="store_true")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args(normalize_cli_global_flags(sys.argv[1:]))
    cp = ControlPlane(args.root)

    dispatch = {
        "discover": cmd_discover,
        "generate-plan": cmd_generate_plan,
        "update-plan": cmd_update_plan,
        "organize": cmd_organize,
        "reconcile-pointers": cmd_reconcile_pointers,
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
