#!/usr/bin/env python3
"""Skill Butler 核心底座：分层配置驱动、路径解析、原子写盘、跨平台归一化哈希、多级分类树、宿主原生保护与软链/联接工具。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

# 基础兜底宿主内置系统目录（实际运行时与配置文件 protected_agent_entries 合并）
PROTECTED_AGENT_ENTRIES = frozenset({".system", "builtin", ".builtin"})

# 计算目录树哈希时忽略的临时或版本控制元数据项
HASH_IGNORED_NAMES = frozenset({".git", "__pycache__", ".DS_Store", "Thumbs.db", ".pytest_cache"})
HASH_IGNORED_SUFFIXES = (".pyc", ".pyo")

LOGICAL_ROOT_PREFIX = "~/.skill-butler"
DEFAULT_FISSION_THRESHOLD = 30

FALLBACK_AGENT_TARGETS = {
    "agents": "~/.agents/skills",
    "claude": "~/.claude/skills",
    "codex": "~/.codex/skills",
    "cursor": "~/.cursor/skills",
    "windsurf": "~/.codeium/windsurf/skills",
    "opencode": "~/.config/opencode/skills",
    "antigravity": "~/.gemini/antigravity/skills",
}


def utc_now_iso() -> str:
    """返回标准 UTC ISO-8601 时间戳。"""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def bundled_repo_root() -> Path:
    """定位当前脚本所属的 butler 目录。"""
    return Path(__file__).resolve().parents[1]


def load_butler_settings(ignore_local: bool = False) -> dict[str, Any]:
    """分层加载公共默认配置（butler.default.yaml）与已脱敏隔离的个人本地配置（local.yaml 或 SKILL_BUTLER_CONFIG）。"""
    cfg_dir = bundled_repo_root() / "config"
    base_cfg = load_yaml(cfg_dir / "butler.default.yaml", default={})

    if not ignore_local:
        env_cfg = os.environ.get("SKILL_BUTLER_CONFIG")
        local_path = Path(env_cfg).expanduser() if env_cfg else (cfg_dir / "local.yaml")
        if local_path.is_file():
            local_cfg = load_yaml(local_path, default={})
            for k, v in local_cfg.items():
                if isinstance(v, dict) and isinstance(base_cfg.get(k), dict):
                    base_cfg[k] = {**base_cfg[k], **v}
                else:
                    base_cfg[k] = v
    return base_cfg


class ControlPlane:
    """配置驱动的控制面目录布局与治理参数解析器（对配置扩展开放，对核心代码修改封闭）。"""

    def __init__(self, root: str | Path | None = None) -> None:
        self.explicit_root = bool(root or os.environ.get("SKILL_BUTLER_HOME"))
        settings = load_butler_settings(ignore_local=self.explicit_root)
        configured_home = settings.get("control_plane_home") or "~/.skill-butler"
        raw = root or os.environ.get("SKILL_BUTLER_HOME") or configured_home
        self.root = Path(raw).expanduser().resolve()
        self.settings = settings

        # 从配置文件统一读取可扩展的保护项、共享目录名、托管域名与治理阈值
        cfg_protected = settings.get("protected_agent_entries") or []
        self.protected_entries: frozenset[str] = PROTECTED_AGENT_ENTRIES | frozenset(cfg_protected)
        self.suite_shared_dir_names: tuple[str, ...] = tuple(
            settings.get("suite_shared_dir_names") or ("shared-references", "_shared", "shared", "common-references")
        )
        self.repo_hosts: tuple[str, ...] = tuple(
            settings.get("repo_hosts")
            or ("github.com", "gitlab.com", "gitee.com", "codeberg.org", "bitbucket.org", "huggingface.co")
        )
        self.external_pointer_scan_paths: tuple[str, ...] = tuple(
            settings.get("external_pointer_scan_paths")
            or (
                "~/.agents/mcp.json",
                "~/.cursor/mcp.json",
                "~/.gemini/config/mcp_config.json",
                "~/.claude/settings.json",
                "~/.codex/config.toml",
                "~/.bashrc",
                "~/.zshrc",
            )
        )
        gov = settings.get("governance") or {}
        self.pinned_budget: int = int(gov.get("pinned_budget_recommendation", 5))
        self.fission_threshold: int = int(gov.get("fission_threshold", DEFAULT_FISSION_THRESHOLD))
        self.similarity_warn_threshold: float = float(gov.get("similarity_warn_threshold", 0.32))
        self.hot_promote_threshold: int = int(gov.get("hot_promote_usage_threshold", 10))

        self.ledger_dir = self.root / "ledger"
        self.views_dir = self.ledger_dir / "views"
        self.taxonomy_path = self.ledger_dir / "taxonomy.yaml"
        self.registry_path = self.ledger_dir / "registry.json"
        self.modifications_path = self.ledger_dir / "modifications.yaml"
        self.agents_config_path = self.ledger_dir / "agents.json"
        self.catalog_path = self.ledger_dir / "catalog.json"
        self.index_path = self.ledger_dir / "INDEX.md"

        self.staging_dir = self.root / "staging"
        self.vault_dir = self.root / "vault"
        self.shared_dir = self.vault_dir / "_shared"
        self.suites_dir = self.vault_dir / "suites"
        self.sources_dir = self.root / "sources"
        self.patches_dir = self.root / "patches"
        self.archive_dir = self.root / "archive"
        self.butler_dir = self.root / "butler"

    def default_agent_targets(self) -> dict[str, Path]:
        """从分层配置文件解析受管宿主 Agent 的扫描目录映射。"""
        cfg_targets = self.settings.get("agent_targets") or FALLBACK_AGENT_TARGETS
        return {k: Path(v).expanduser().resolve() for k, v in cfg_targets.items()}

    def default_enabled_agents(self) -> list[str]:
        """返回默认启用的宿主 Agent 标识列表。"""
        return list(self.settings.get("default_enabled_agents") or ["agents", "claude", "codex"])

    def to_logical_path(self, path: Path) -> str:
        """将控制面内部物理路径转换为规范逻辑路径（~/.skill-butler/...），保持台账跨环境一致。"""
        resolved = path.resolve()
        try:
            rel = resolved.relative_to(self.root)
            return f"{LOGICAL_ROOT_PREFIX}/{rel.as_posix()}"
        except ValueError:
            return resolved.as_posix()

    def resolve_path(self, logical_or_raw: str) -> Path:
        """将台账中的逻辑路径还原为当前控制面实例下的真实物理路径。"""
        if logical_or_raw == LOGICAL_ROOT_PREFIX:
            return self.root
        prefix = f"{LOGICAL_ROOT_PREFIX}/"
        if logical_or_raw.startswith(prefix):
            return (self.root / logical_or_raw[len(prefix) :]).resolve()
        return Path(logical_or_raw).expanduser().resolve()


def atomic_write_text(path: Path, content: str) -> None:
    """同目录临时文件写入后通过 os.replace 原子替换，防止中途异常中断损坏台账。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def atomic_write_json(path: Path, data: Any) -> None:
    """原子写入格式化 JSON（UTF-8，保留中文字符）。"""
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def atomic_write_yaml(path: Path, data: Any) -> None:
    """原子写入格式化 YAML（UTF-8，保留键序与中文字符）。"""
    rendered = yaml.safe_dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False)
    atomic_write_text(path, rendered)


def load_json(path: Path, default: Any = None) -> Any:
    """读取 JSON 文件；若不存在且提供了默认值则返回默认值。"""
    if not path.exists():
        if default is not None:
            return default
        raise FileNotFoundError(f"未找到 JSON 文件: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def load_yaml(path: Path, default: Any = None) -> Any:
    """读取 YAML 文件；空文件返回默认值或空字典。"""
    if not path.exists():
        if default is not None:
            return default
        raise FileNotFoundError(f"未找到 YAML 文件: {path}")
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded if loaded is not None else ({} if default is None else default)


def compute_tree_hash(directory: Path) -> str:
    """计算目录树的确定性 SHA-256 哈希；文本文件归一化换行符以消除 Windows CRLF 伪漂移。"""
    if not directory.is_dir():
        raise NotADirectoryError(f"目标不是有效目录: {directory}")

    hasher = hashlib.sha256()
    files: list[tuple[str, Path]] = []

    for root, dirnames, filenames in os.walk(directory, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in HASH_IGNORED_NAMES)
        root_path = Path(root)
        for fname in sorted(filenames):
            if fname in HASH_IGNORED_NAMES or fname.endswith(HASH_IGNORED_SUFFIXES):
                continue
            fpath = root_path / fname
            if is_dir_link(fpath) or fpath.is_symlink():
                rel = fpath.relative_to(directory).as_posix()
                target = str(read_link_target(fpath))
                hasher.update(f"LINK:{rel}->{target}\0".encode("utf-8"))
                continue
            if fpath.is_file():
                rel = fpath.relative_to(directory).as_posix()
                files.append((rel, fpath))

    for rel, fpath in sorted(files, key=lambda item: item[0]):
        hasher.update(f"FILE:{rel}\0".encode("utf-8"))
        raw = fpath.read_bytes()
        if b"\x00" not in raw:
            try:
                text = raw.decode("utf-8")
                normalized = text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")
                hasher.update(normalized)
                hasher.update(b"\0")
                continue
            except UnicodeDecodeError:
                pass
        hasher.update(raw)
        hasher.update(b"\0")

    return f"sha256:{hasher.hexdigest()}"


def parse_skill_frontmatter(skill_md_path: Path) -> dict[str, Any]:
    """解析 SKILL.md 顶部 YAML Frontmatter；兼容第三方技能常见的未转义冒号容错提取。"""
    text = skill_md_path.read_text(encoding="utf-8", errors="replace")
    match = re.match(r"^\s*---\r?\n(.*?)\r?\n---\r?\n?", text, re.DOTALL)
    fallback_name = skill_md_path.parent.name
    if not match:
        return {"name": fallback_name, "description": ""}

    block = match.group(1)
    try:
        parsed = yaml.safe_load(block)
        if isinstance(parsed, dict):
            return {
                "name": str(parsed.get("name") or fallback_name).strip(),
                "description": " ".join(str(parsed.get("description") or "").split()),
                "raw": parsed,
            }
    except yaml.YAMLError:
        pass

    m_name = re.search(r"^name:\s*(.+)$", block, re.MULTILINE)
    m_desc = re.search(r"^description:\s*(.+)$", block, re.MULTILINE)
    return {
        "name": m_name.group(1).strip().strip("\"'") if m_name else fallback_name,
        "description": m_desc.group(1).strip().strip("\"'") if m_desc else "",
        "raw": {},
    }


def _child_map(node: dict[str, Any]) -> dict[str, Any]:
    """统一读取分类节点的下级字典（兼容 children 与旧版 subdomains 键名）。"""
    if "children" in node and isinstance(node["children"], dict):
        return node["children"]
    if "subdomains" in node and isinstance(node["subdomains"], dict):
        return node["subdomains"]
    return {}


class Taxonomy:
    """支持预设三级与动态裂变扩展（L2/L3/L4+）的规范多级功能分类树引擎。"""

    def __init__(self, data: dict[str, Any], source_path: Path | None = None, default_fission: int = DEFAULT_FISSION_THRESHOLD) -> None:
        self.raw = data
        self.source_path = source_path
        self.fission_threshold = int(data.get("fission_threshold", default_fission))
        self.domains: dict[str, dict[str, Any]] = data.get("domains", {})

    @classmethod
    def load(cls, cp: ControlPlane) -> "Taxonomy":
        path = cp.taxonomy_path if cp.taxonomy_path.exists() else (bundled_repo_root() / "config" / "taxonomy.yaml")
        return cls(
            load_yaml(path, default={"schema_version": "1.2", "fission_threshold": cp.fission_threshold, "domains": {}}),
            path,
            default_fission=cp.fission_threshold,
        )

    def validate(self, category_path: str) -> list[str]:
        """校验多级分类路径（至少两级，支持三级及裂变后的更深层级），返回各级节点名列表。"""
        parts = [p.strip() for p in category_path.strip("/").split("/") if p.strip()]
        if len(parts) < 2:
            raise ValueError(
                f"分类路径 '{category_path}' 不符合多级规范，至少需包含两级（如 'engineering/ai-systems' 或三级 'engineering/ai-systems/agent-orchestration'）。"
            )

        curr_map = self.domains
        traversed: list[str] = []
        for depth, seg in enumerate(parts):
            if seg not in curr_map:
                prefix = "/".join(traversed) if traversed else "<root>"
                valid = ", ".join(curr_map.keys()) or "(无下级子类，可通过 add-category 动态注册)"
                raise ValueError(f"分类层级 '{prefix}' 下不存在子类 '{seg}'（depth={depth + 1}）；当前可选: {valid}")
            node = curr_map[seg]
            traversed.append(seg)
            curr_map = _child_map(node)
        return parts

    def get_node(self, category_path: str) -> dict[str, Any]:
        """按验证通过的多级路径获取对应分类节点字典。"""
        parts = self.validate(category_path)
        node = self.domains[parts[0]]
        for seg in parts[1:]:
            node = _child_map(node)[seg]
        return node

    def children_of(self, category_path: str) -> dict[str, Any]:
        """获取指定分类路径的直属下级子类映射。"""
        return _child_map(self.get_node(category_path))

    def describe(self, category_path: str) -> str:
        """返回多级分类完整链路的人类可读标题。"""
        parts = self.validate(category_path)
        titles: list[str] = []
        curr_map = self.domains
        for seg in parts:
            node = curr_map[seg]
            titles.append(node.get("title", seg))
            curr_map = _child_map(node)
        return " / ".join(titles)

    def add_category(self, category_path: str, title: str, summary: str) -> str:
        """动态注册第三级（或更深裂变层级/新二级）规范分类节点并原子写回 taxonomy.yaml。"""
        parts = [p.strip() for p in category_path.strip("/").split("/") if p.strip()]
        if len(parts) < 2:
            raise ValueError("新增分类至少需要 '<domain>/<subdomain>' 两级路径，推荐注册 '<domain>/<subdomain>/<topic>' 三级子类。")
        for seg in parts:
            if not re.match(r"^[a-z0-9][a-z0-9_-]*$", seg):
                raise ValueError(f"分类标识 '{seg}' 格式不合法，仅允许小写字母、数字、连字符与下划线。")

        parent_parts, leaf = parts[:-1], parts[-1]
        if parent_parts[0] not in self.domains:
            valid = ", ".join(self.domains.keys())
            raise ValueError(f"未知的一级领域 '{parent_parts[0]}'；请在既有领域下扩展: {valid}")

        parent_node = self.domains[parent_parts[0]]
        for seg in parent_parts[1:]:
            cmap = _child_map(parent_node)
            if seg not in cmap:
                raise ValueError(f"父级分类节点 '{'/'.join(parent_parts)}' 尚未存在，请按层级逐级注册。")
            parent_node = cmap[seg]

        target_children = parent_node.setdefault("children", {})
        if "subdomains" in parent_node and parent_node["subdomains"] is not target_children:
            target_children = parent_node["subdomains"]

        canonical = "/".join(parts)
        if leaf in target_children:
            raise ValueError(f"分类节点 '{canonical}' 已存在，无需重复注册。")

        target_children[leaf] = {"title": title.strip(), "summary": summary.strip()}
        if self.source_path:
            atomic_write_yaml(self.source_path, self.raw)
        return canonical


def scan_host_builtin_skills(
    agent_dirs: dict[str, Path], protected_entries: frozenset[str] = PROTECTED_AGENT_ENTRIES
) -> dict[str, list[str]]:
    """以纯只读方式扫描各宿主 Agent 内置原生技能（如 .system/、builtin/skills/），用于防改动与防同名遮蔽。"""
    builtins: dict[str, set[str]] = {}

    def _record(skill_name: str, source_tag: str) -> None:
        if skill_name:
            builtins.setdefault(skill_name, set()).add(source_tag)

    for ag_name, ag_dir in agent_dirs.items():
        for prot in protected_entries:
            pdir = ag_dir / prot
            if pdir.is_dir():
                for sm in pdir.rglob("SKILL.md"):
                    fm = parse_skill_frontmatter(sm)
                    _record(fm["name"], f"{ag_name}:{prot}")
                    _record(sm.parent.name, f"{ag_name}:{prot}")

        parent_builtin = ag_dir.parent / "builtin" / "skills"
        if parent_builtin.is_dir():
            for sm in parent_builtin.rglob("SKILL.md"):
                fm = parse_skill_frontmatter(sm)
                _record(fm["name"], f"{ag_name}:builtin")
                _record(sm.parent.name, f"{ag_name}:builtin")

    return {k: sorted(v) for k, v in builtins.items()}


def is_dir_link(path: Path) -> bool:
    """判断路径是否为目录符号链接或 Windows NTFS 目录联接（Junction）。"""
    if path.is_symlink():
        return True
    is_junc = getattr(path, "is_junction", None)
    return bool(is_junc and is_junc())


def read_link_target(path: Path) -> Path:
    """读取符号链接或 NTFS Junction 指向的真实目标路径。"""
    try:
        raw = os.readlink(path)
        if raw.startswith("\\\\?\\"):
            raw = raw[4:]
        target = Path(raw)
        if not target.is_absolute():
            target = (path.parent / target).resolve()
        return target.resolve()
    except OSError:
        return path.resolve()


def create_dir_link(target_dir: Path, link_path: Path) -> str:
    """跨平台建立目录挂载链接：优先使用目录 Symlink，Windows 无特权时自动回退 NTFS Junction。"""
    target_resolved = target_dir.resolve()
    if not target_resolved.is_dir():
        raise NotADirectoryError(f"挂载源目录不存在: {target_resolved}")

    if link_path.exists() or is_dir_link(link_path):
        raise FileExistsError(f"挂载目标位置已存在文件或目录: {link_path}")

    link_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(str(target_resolved), str(link_path), target_is_directory=True)
        return "symlink"
    except OSError:
        if os.name != "nt":
            raise
        import _winapi

        _winapi.CreateJunction(str(target_resolved), str(link_path))
        return "junction"


def remove_dir_link(link_path: Path, protected_entries: frozenset[str] = PROTECTED_AGENT_ENTRIES) -> None:
    """安全移除目录软链或 NTFS Junction；严格拒绝删除真实物理目录，防止误伤源数据或宿主内置项。"""
    if link_path.name in protected_entries:
        raise PermissionError(f"只读保护拦截：严禁移除宿主内置系统目录 '{link_path}'！")
    if not is_dir_link(link_path):
        if not link_path.exists():
            return
        raise PermissionError(f"安全拦截：'{link_path}' 是真实物理目录而非挂载链接，拒绝作为软链卸载！")

    if os.name == "nt":
        os.rmdir(link_path)
    else:
        link_path.unlink()


def tokenize_terms(text: str) -> set[str]:
    """提取中英文检索词元（英文保留完整连字符标识并同步切分连字符/下划线子词干，中文提取连续双字词组以兼顾零依赖召回）。"""
    lowered = text.lower()
    raw_ascii = re.findall(r"[a-z0-9][a-z0-9_-]*", lowered)
    tokens = set(raw_ascii)
    for tok in raw_ascii:
        if "-" in tok or "_" in tok:
            for sub in re.split(r"[-_]+", tok):
                if len(sub) >= 2:
                    tokens.add(sub)
    for chunk in re.findall(r"[\u4e00-\u9fff]+", lowered):
        if len(chunk) == 1:
            tokens.add(chunk)
        else:
            for i in range(len(chunk) - 1):
                tokens.add(chunk[i : i + 2])
    return tokens


def normalize_cli_global_flags(argv: list[str]) -> list[str]:
    """支持将 --json 与 --root <dir> 放在命令行的任意位置（前置于子命令之前供 argparse 统一解析，消除尾部参数报错）。"""
    hoisted: list[str] = []
    rest: list[str] = []
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        if tok == "--json":
            if "--json" not in hoisted:
                hoisted.append("--json")
            idx += 1
        elif tok == "--root" and idx + 1 < len(argv):
            hoisted.extend(["--root", argv[idx + 1]])
            idx += 2
        elif tok.startswith("--root="):
            hoisted.append(tok)
            idx += 1
        else:
            rest.append(tok)
            idx += 1
    return [*hoisted, *rest]


def emit_output(payload: dict[str, Any], as_json: bool = False) -> None:
    """统一输出结构化结果。"""
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for k, v in payload.items():
            if isinstance(v, (dict, list)):
                print(f"{k}: {json.dumps(v, ensure_ascii=False, indent=2)}")
            else:
                print(f"{k}: {v}")
