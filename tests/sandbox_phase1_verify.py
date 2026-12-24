#!/usr/bin/env python3
"""Phase 1 沙箱最小闭环与核心不变量自动化验收脚本（全程在临时目录运行，零触碰系统真实目录）。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "butler" / "scripts"
LEDGER_OPS = SCRIPTS_DIR / "ledger_ops.py"
MOUNT_MGR = SCRIPTS_DIR / "mount_mgr.py"


def run_cli(script: Path, cp_root: Path, *args: str, expect_ok: bool = True) -> dict:
    cmd = [sys.executable, str(script), "--root", str(cp_root), "--json", *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if expect_ok and proc.returncode != 0:
        raise AssertionError(f"命令意外失败 ({proc.returncode}): {' '.join(args)}\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
    if not expect_ok and proc.returncode == 0:
        raise AssertionError(f"命令应当被门禁拦截但却成功了: {' '.join(args)}\nSTDOUT: {proc.stdout}")
    return json.loads(proc.stdout) if proc.stdout.strip().startswith("{") else {"raw": proc.stdout}


def write_mock_skill(folder: Path, name: str, desc: str, body: str = "正文指令") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\n{body}\n",
        encoding="utf-8",
    )
    return folder


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="skill_butler_p1_") as tmp:
        base = Path(tmp)
        cp_root = base / "control_plane"
        fixtures = base / "fixtures"
        sandbox_agents = base / "mock_agents"

        # 准备模拟 Agent 目录（含 Codex .system 保护目录）
        claude_skills = sandbox_agents / "claude" / "skills"
        codex_skills = sandbox_agents / "codex" / "skills"
        (codex_skills / ".system" / "skill-creator").mkdir(parents=True)

        print("-> 测试控制面初始化与沙箱 Agent 注册...")
        res = run_cli(LEDGER_OPS, cp_root, "init")
        assert res["status"] == "initialized"
        run_cli(MOUNT_MGR, cp_root, "register-agent", "claude", str(claude_skills))
        run_cli(MOUNT_MGR, cp_root, "register-agent", "codex", str(codex_skills))

        print("-> 测试多级分类强制校验（拒绝扁平或未定义类目）...")
        sdd_src = write_mock_skill(
            fixtures / "sdd-guardrail",
            "sdd-guardrail",
            "规约驱动开发全阶段守卫，贯穿需求澄清、方案设计与实现验收全流程",
        )
        run_cli(LEDGER_OPS, cp_root, "stage", str(sdd_src))
        # 扁平分类必须被拦截
        err = run_cli(LEDGER_OPS, cp_root, "commit", "sdd-guardrail", "--category", "engineering", expect_ok=False)
        assert "多级规范" in err["error"]
        # always_on 缺少理由必须被拦截
        err2 = run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "sdd-guardrail",
            "--category",
            "engineering/architecture",
            "--residency",
            "always_on",
            expect_ok=False,
        )
        assert "常驻理由" in err2["error"]
        # 规范多级分类 + always_on 理由通过
        ok_sdd = run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "sdd-guardrail",
            "--category",
            "engineering/architecture",
            "--tags",
            "sdd,architecture,guardrail",
            "--residency",
            "always_on",
            "--residency-reason",
            "贯穿软件研发全阶段的核心工程规约守卫",
        )
        assert ok_sdd["status"] == "committed"

        print("-> 测试自带分类与共享目录的成套技能集（Skill Suite）识别与入库...")
        suite_repo = fixtures / "Mini-Research-Suite"
        (suite_repo / "shared-references").mkdir(parents=True)
        (suite_repo / "shared-references" / "contract.md").write_text("共享契约规范\n", encoding="utf-8")
        s_lit = write_mock_skill(
            suite_repo / "skills" / "discovery" / "lit-scan",
            "lit-scan",
            "快速检索与筛选前沿学术文献",
            "参见 [契约](../shared-references/contract.md)",
        )
        s_draft = write_mock_skill(
            suite_repo / "skills" / "writing" / "paper-draft",
            "paper-draft",
            "根据实验结论撰写学术论文初稿",
            "参见 [契约](../shared-references/contract.md)",
        )

        insp = run_cli(LEDGER_OPS, cp_root, "inspect-source", str(suite_repo))
        assert insp["detected_kind"] == "skill_suite"
        assert insp["skill_count"] == 2
        assert "shared-references" in insp["shared_dir_candidates"]

        run_cli(
            LEDGER_OPS,
            cp_root,
            "register-suite",
            "mini-research",
            "--title",
            "Mini Research Suite",
            "--description",
            "端到端学术调研与写作套件",
            "--shared-dir",
            str(suite_repo / "shared-references"),
            "--entrypoints",
            "lit-scan",
            "--category",
            "research/literature",
        )

        run_cli(LEDGER_OPS, cp_root, "stage", str(s_lit))
        run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "lit-scan",
            "--category",
            "research/literature",
            "--suite",
            "mini-research",
            "--tags",
            "literature,arxiv",
        )

        run_cli(LEDGER_OPS, cp_root, "stage", str(s_draft))
        commit_draft = run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "paper-draft",
            "--category",
            "research/literature",
            "--suite",
            "mini-research",
            "--tags",
            "paper,latex",
            "--routing-hint",
            "套件内已有实验结论报告时使用",
        )
        # 验证套件成员扁平存放时 ../shared-references/contract.md 相对路径零修改可达
        draft_phys = cp_root / commit_draft["vault_path"].removeprefix("~/.skill-butler/")
        assert draft_phys.parent.name == "mini-research"
        rel_contract = (draft_phys / ".." / "shared-references" / "contract.md").resolve()
        assert rel_contract.is_file(), f"共享目录相对引用断裂: {rel_contract}"

        print("-> 测试完全重复拦截、异源同名冲突消歧、已弃用降权与元技能标识...")
        # 完全同内容哈希重复拦截
        run_cli(LEDGER_OPS, cp_root, "stage", str(s_lit), "--id", "lit-scan-copy")
        dup_err = run_cli(
            LEDGER_OPS, cp_root, "commit", "lit-scan-copy", "--category", "research/literature", expect_ok=False
        )
        assert "重复资产拦截" in dup_err["error"]
        run_cli(LEDGER_OPS, cp_root, "abort", "lit-scan-copy")

        # 异源同名技能 paper-draft：不加命名空间与 routing_hint 必须被拦截
        other_draft = write_mock_skill(
            fixtures / "ext-paper-draft",
            "paper-draft",
            "从纯代码提交历史逆向提炼并生成论文方法章节",
            "不同来源的同名技能实现",
        )
        st_hom = run_cli(LEDGER_OPS, cp_root, "stage", str(other_draft), "--id", "paper-draft-cand")
        assert len(st_hom["precheck"]["homonyms"]) == 1

        # 缺少命名空间 ID 拦截
        run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "paper-draft-cand",
            "--id",
            "paper-draft",
            "--category",
            "research/manuscript",
            expect_ok=False,
        )
        # 有命名空间但缺 routing_hint 拦截
        run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "paper-draft-cand",
            "--id",
            "code2paper--paper-draft",
            "--category",
            "research/manuscript",
            expect_ok=False,
        )
        # 命名空间 + routing_hint 通过
        run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "paper-draft-cand",
            "--id",
            "code2paper--paper-draft",
            "--category",
            "research/manuscript",
            "--tags",
            "paper,git-diff",
            "--role",
            "specialized",
            "--routing-hint",
            "仅在只有代码仓库与 Git 提交而无实验叙事初稿时选用",
        )

        # 已弃用技能 vs 主力技能检索排序 + 元技能自动识别
        dep_skill = write_mock_skill(fixtures / "poster-v1", "poster-v1", "旧版学术海报生成工具")
        new_skill = write_mock_skill(fixtures / "poster-html", "poster-html", "新一代 HTML 学术会议海报生成流水线")
        meta_skill = write_mock_skill(fixtures / "skill-finder", "skill-finder", "检索外部仓库并核验 Skill 质量")

        run_cli(LEDGER_OPS, cp_root, "stage", str(dep_skill))
        run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "poster-v1",
            "--category",
            "communication/presentations",
            "--role",
            "deprecated",
            "--superseded-by",
            "poster-html",
        )
        run_cli(LEDGER_OPS, cp_root, "stage", str(new_skill))
        run_cli(
            LEDGER_OPS,
            cp_root,
            "commit",
            "poster-html",
            "--category",
            "communication/presentations",
            "--role",
            "primary",
            "--conflict-group",
            "academic-poster",
            "--routing-hint",
            "默认首选会议海报方案",
        )
        run_cli(LEDGER_OPS, cp_root, "stage", str(meta_skill))
        run_cli(LEDGER_OPS, cp_root, "commit", "skill-finder", "--category", "meta/discovery")

        srch = run_cli(LEDGER_OPS, cp_root, "search", "学术海报")
        assert srch["results"][0]["skill_id"] == "poster-html", f"主力技能未排第一: {srch['results']}"

        print("-> 测试跨 Agent 挂载、双轨常驻审计豁免与无损卸载...")
        run_cli(MOUNT_MGR, cp_root, "mount-butler")
        run_cli(
            MOUNT_MGR,
            cp_root,
            "pin",
            "sdd-guardrail",
            "--always-on",
            "--reason",
            "全阶段工程规约守卫",
        )
        run_cli(MOUNT_MGR, cp_root, "pin", "poster-html")

        st = run_cli(MOUNT_MGR, cp_root, "status")
        assert ".system" in st["agents"]["codex"]["protected_entries"]
        mounted_names = {x["name"] for x in st["agents"]["claude"]["mounted_links"]}
        assert mounted_names == {"skill-butler", "sdd-guardrail", "poster-html"}

        # 审计检查：sdd-guardrail (always_on, usage=0) 必须豁免冷门降级；poster-html (pinned, usage=0) 应被标记为冷置顶
        aud = run_cli(LEDGER_OPS, cp_root, "audit")
        assert "sdd-guardrail" in aud["always_on_exempted"]
        assert "sdd-guardrail" not in aud["cold_pinned_demote_candidates"]
        assert "poster-html" in aud["cold_pinned_demote_candidates"]

        # 卸载 poster-html，确保软链移除而 vault 源目录完好无损
        run_cli(MOUNT_MGR, cp_root, "unpin", "poster-html")
        assert not (claude_skills / "poster-html").exists()
        use_res = run_cli(LEDGER_OPS, cp_root, "record-use", "poster-html")
        assert use_res["usage_count"] == 1
        assert Path(use_res["skill_md_path"]).is_file()

        print("-> 测试四层渐进视图规范性与标题无序号红线...")
        index_md = (cp_root / "ledger" / "INDEX.md").read_text(encoding="utf-8")
        assert "suite:mini-research" in index_md
        assert "research/manuscript" in index_md
        for doc_file in [cp_root / "ledger" / "INDEX.md", *(cp_root / "ledger" / "views").glob("*.md")]:
            for line in doc_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("#"):
                    assert not re.match(r"^#+\s*([0-9]+[\.\、]|[一二三四五六七八九十]+[\.\、])", line), (
                        f"发现带前导序号的标题: {doc_file.name} -> {line}"
                    )

        print("-> 测试软删除归档、无损恢复与物理删除高危门禁 (--dry-run & --confirm)...")
        run_cli(LEDGER_OPS, cp_root, "archive", "poster-v1")
        browse_comm = run_cli(LEDGER_OPS, cp_root, "browse", "communication")
        assert all(x["id"] != "poster-v1" for x in browse_comm["skills"])

        run_cli(LEDGER_OPS, cp_root, "restore", "poster-v1")
        browse_comm2 = run_cli(LEDGER_OPS, cp_root, "browse", "communication")
        assert any(x["id"] == "poster-v1" for x in browse_comm2["skills"])

        # 未归档直接 purge 必须拦截
        run_cli(LEDGER_OPS, cp_root, "purge", "poster-v1", "--confirm", expect_ok=False)
        run_cli(LEDGER_OPS, cp_root, "archive", "poster-v1")

        # --dry-run 仅预览不删除
        dry = run_cli(LEDGER_OPS, cp_root, "purge", "poster-v1", "--dry-run")
        assert dry["status"] == "dry_run_preview"
        assert (cp_root / "archive" / "poster-v1" / "SKILL.md").is_file()

        # 不带 --confirm 必须以非 0 退出码拦截且不删除文件
        run_cli(LEDGER_OPS, cp_root, "purge", "poster-v1", expect_ok=False)
        assert (cp_root / "archive" / "poster-v1" / "SKILL.md").is_file()

        # 显式 --confirm 彻底移除
        purged = run_cli(LEDGER_OPS, cp_root, "purge", "poster-v1", "--confirm")
        assert purged["status"] == "purged"
        assert not (cp_root / "archive" / "poster-v1").exists()

        print("\n[全部通过] Phase 1 核心底座、多级渐进披露、成套技能集、双轨常驻与长尾门禁沙箱验收成功！")


if __name__ == "__main__":
    main()
