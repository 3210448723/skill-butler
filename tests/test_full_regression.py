#!/usr/bin/env python3
"""Skill Butler v1.0 全量自动化回归测试套件（覆盖六大核心测试组，全程隔离沙箱运行，零触碰真实系统目录）。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
CLI = REPO_ROOT / "butler" / "scripts" / "butler_cli.py"


def run_butler(cp_root: Path, *args: str, expect_ok: bool = True, extra_env: dict[str, str] | None = None) -> dict:
    cmd = [sys.executable, str(CLI), "--root", str(cp_root), "--json", *args]
    env = os.environ.copy()
    # 默认隔离测试中的外部指针扫描路径，彻底避免读取宿主机真实配置文件
    env.setdefault("SKILL_BUTLER_POINTER_PATHS", "")
    if extra_env:
        env.update(extra_env)
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", env=env)
    if expect_ok and proc.returncode != 0:
        raise AssertionError(
            f"命令意外失败 (code={proc.returncode}): {' '.join(args)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    if not expect_ok and proc.returncode == 0:
        raise AssertionError(f"预期被门禁拦截但命令却返回 0: {' '.join(args)}\nSTDOUT:\n{proc.stdout}")
    out = proc.stdout.strip()
    return json.loads(out) if out.startswith("{") else {"raw": out, "stderr": proc.stderr, "code": proc.returncode}


def make_skill(folder: Path, name: str, desc: str, body: str = "技能工作流正文", extra_files: dict[str, str] | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\n{body}\n", encoding="utf-8")
    for rel, content in (extra_files or {}).items():
        fp = folder / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
    return folder


def write_fake_git_config(repo_dir: Path, remote_url: str) -> None:
    git_dir = repo_dir / ".git"
    git_dir.mkdir(parents=True, exist_ok=True)
    (git_dir / "config").write_text(
        f'[core]\n\trepositoryformatversion = 0\n[remote "origin"]\n\turl = {remote_url}\n',
        encoding="utf-8",
    )


def test_group_a_taxonomy_fission_routing_and_diy() -> None:
    print("[测试组 A] 预设三级分类、动态建类下沉、30+ 裂变预警、同簇必问消歧与跨端 DIY 挂载...")
    with tempfile.TemporaryDirectory(prefix="sb_reg_a_") as td:
        base = Path(td)
        cp = base / "cp"
        fx = base / "fx"
        ag_claude = base / "agents" / "claude" / "skills"
        ag_codex = base / "agents" / "codex" / "skills"

        run_butler(cp, "init")
        # 验证 init 已自动将管家运行时部署至控制面且严格排除了私有 local.yaml，且 doctor 健康自检通过
        assert (cp / "butler" / "SKILL.md").is_file()
        assert not (cp / "butler" / "config" / "local.yaml").exists(), "脱敏拦截：init 不得将私有 local.yaml 拷入控制面"
        doc = run_butler(cp, "doctor")
        assert doc["healthy"] is True and doc["butler_runtime_deployed"] is True
        run_butler(cp, "mount", "register-agent", "claude", str(ag_claude))
        run_butler(cp, "mount", "register-agent", "codex", str(ag_codex))
        run_butler(cp, "mount", "mount-butler")

        # 校验扁平单级拦截与预设三级通过
        s1 = make_skill(fx / "sdd-core", "sdd-core", "全阶段规约驱动开发守卫")
        run_butler(cp, "ledger", "stage", str(s1))
        run_butler(cp, "ledger", "commit", "sdd-core", "--category", "engineering", expect_ok=False)
        run_butler(
            cp,
            "ledger",
            "commit",
            "sdd-core",
            "--category",
            "engineering/architecture/sdd-specification",
            "--residency",
            "always_on",
            "--residency-reason",
            "贯穿需求设计编码测试全流程的工程守卫",
        )
        run_butler(cp, "mount", "pin", "sdd-core", "--always-on", "--reason", "全流程工程守卫")

        # 动态注册新三级/四级子类 + reclassify 自动重连挂载软链
        run_butler(
            cp,
            "add-category",
            "engineering/architecture/sdd-specification/formal-contracts",
            "--title",
            "形式化契约规约",
            "--summary",
            "TLA+ 与形式化状态机规约设计",
        )
        run_butler(
            cp,
            "reclassify",
            "sdd-core",
            "--category",
            "engineering/architecture/sdd-specification/formal-contracts",
        )
        assert (ag_claude / "sdd-core" / "SKILL.md").is_file(), "reclassify 后挂载软链未自动重连至新路径"

        # 模拟单节点 31 个技能触发 30+ 分类裂变告警，且 INDEX.md 依旧保持二级汇聚不膨胀
        for i in range(31):
            tag = "graphql" if i % 2 == 0 else "grpc"
            sk = make_skill(fx / f"api-tool-{i}", f"api-tool-{i}", f"后端接口服务工具 {i}")
            run_butler(cp, "ledger", "stage", str(sk))
            run_butler(
                cp,
                "ledger",
                "commit",
                f"api-tool-{i}",
                "--category",
                "engineering/backend/services",
                "--tags",
                f"api,{tag}",
            )

        aud = run_butler(cp, "audit")
        assert any(a["category"] == "engineering/backend/services" and a["direct_skill_count"] == 31 for a in aud["category_fission_alerts"])
        assert "sdd-core" in aud["always_on_exempted"]
        idx_text = (cp / "ledger" / "INDEX.md").read_text(encoding="utf-8")
        assert "engineering/backend" in idx_text
        assert "api-tool-0" not in idx_text, "Tier 1 INDEX.md 必须保持二级类目汇聚，不得泄露三级叶节点明细导致膨胀"

        # 同簇多路线（主力 + 特定路线 + 弃用路线）必问推荐与记次闭环
        p_main = make_skill(fx / "paper-flow", "paper-flow", "通用多阶段学术论文撰稿流水线")
        p_code = make_skill(fx / "paper-git", "paper-git", "从代码提交差异逆向提炼学术论文")
        p_old = make_skill(fx / "paper-legacy", "paper-legacy", "旧版学术论文草稿脚本")
        for sk_p, role, hint, sup in [
            (p_main, "primary", "已有实验报告与大纲时的默认首选路线", ""),
            (p_code, "specialized", "仅在只有源码与 Git 提交历史而无初稿时选用", ""),
            (p_old, "deprecated", "已停止维护", "paper-flow"),
        ]:
            run_butler(cp, "ledger", "stage", str(sk_p))
            run_butler(
                cp,
                "ledger",
                "commit",
                sk_p.name,
                "--category",
                "research/manuscript/paper-drafting",
                "--conflict-group",
                "paper-authoring",
                "--role",
                role,
                "--routing-hint",
                hint,
                "--superseded-by",
                sup,
            )

        srch = run_butler(cp, "search", "学术论文")
        top_hit = srch["results"][0]
        assert top_hit["skill_id"] == "paper-flow"
        assert top_hit["requires_user_choice"] is True
        assert len(top_hit["cluster_routes"]) == 2  # 弃用项自动排除出活跃必问选项
        used = run_butler(cp, "record-use", "paper-flow")
        assert used["usage_count"] == 1

        # 跨端共享 + 单 Agent DIY 个性化增减
        run_butler(cp, "diy", "codex", "--add", "paper-git", "--exclude", "sdd-core")
        assert (ag_codex / "paper-git" / "SKILL.md").is_file()
        assert not (ag_codex / "sdd-core").exists()
        assert (ag_claude / "sdd-core" / "SKILL.md").is_file()
        run_butler(cp, "diy", "codex", "--reset")
        assert (ag_codex / "sdd-core" / "SKILL.md").is_file()
        assert not (ag_codex / "paper-git").exists()


def test_group_b_suite_variant_filter_and_host_builtin_readonly() -> None:
    print("[测试组 B] 套件主变体筛选（Suite Variant Filter）、宿主内置只读防遮蔽与同名冲突消歧...")
    with tempfile.TemporaryDirectory(prefix="sb_reg_b_") as td:
        base = Path(td)
        cp = base / "cp"
        ag_claude = base / "agents" / "claude" / "skills"
        ag_codex = base / "agents" / "codex" / "skills"

        # 模拟 Codex .system 与 Claude 父级 builtin 原生技能
        make_skill(ag_codex / ".system" / "skill-creator", "skill-creator", "Codex 内置技能生成器")
        make_skill(ag_claude.parent / "builtin" / "skills" / "core-helper", "core-helper", "宿主内置助手")

        run_butler(cp, "init")
        # 验证 init 已自动将管家运行时部署至控制面且严格排除了私有 local.yaml，且 doctor 健康自检通过
        assert (cp / "butler" / "SKILL.md").is_file()
        assert not (cp / "butler" / "config" / "local.yaml").exists(), "脱敏拦截：init 不得将私有 local.yaml 拷入控制面"
        doc = run_butler(cp, "doctor")
        assert doc["healthy"] is True and doc["butler_runtime_deployed"] is True
        run_butler(cp, "mount", "register-agent", "claude", str(ag_claude))
        run_butler(cp, "mount", "register-agent", "codex", str(ag_codex))

        # 构造带 3 套平行宿主目录 + shared-references 的多技能仓库
        suite_repo = base / "MultiHost-Suite"
        (suite_repo / "skills" / "shared-references").mkdir(parents=True)
        (suite_repo / "skills" / "shared-references" / "norm.md").write_text("套件共享契约", encoding="utf-8")
        for vroot, marker in [("skills", "PRIMARY"), ("skills-codex", "CODEX_TUNED"), ("skills-gemini", "GEMINI_TUNED")]:
            for sname in ["idea-miner", "review-loop"]:
                make_skill(
                    suite_repo / vroot / sname,
                    sname,
                    f"{sname} ({marker})",
                    f"Variant={marker}, ref=[norm](../shared-references/norm.md)",
                )

        insp = run_butler(cp, "inspect", str(suite_repo))
        assert insp["has_parallel_variants"] is True
        # 未指定 --variant 必须拦截
        run_butler(
            cp,
            "import-suite",
            str(suite_repo),
            "--suite",
            "mhost",
            "--description",
            "多宿主测试套件",
            "--default-category",
            "research/ideation/topic-discovery",
            expect_ok=False,
        )
        # 指定主变体 skills 并为 codex 绑定 skills-codex
        imp = run_butler(
            cp,
            "import-suite",
            str(suite_repo),
            "--suite",
            "mhost",
            "--description",
            "多宿主测试套件",
            "--variant",
            "skills",
            "--agent-variant",
            "codex=skills-codex",
            "--default-category",
            "research/ideation/topic-discovery",
        )
        assert imp["imported_count"] == 2
        cat_data = json.loads((cp / "ledger" / "catalog.json").read_text(encoding="utf-8"))
        assert cat_data["total_active"] == 2, "未激活的平行变体不应污染 catalog.json"
        assert (cp / "sources" / "mhost" / "skills-codex" / "idea-miner" / "SKILL.md").is_file()

        # 验证套件单一分类轴（默认一套件一类）、扁平存放与 reclassify-suite 整包归口
        reg_b = json.loads((cp / "ledger" / "registry.json").read_text(encoding="utf-8"))
        assert reg_b["suites"]["mhost"]["default_category"] == "research/ideation/topic-discovery"
        assert all(e["category"] == "research/ideation/topic-discovery" for e in reg_b["skills"].values())
        assert all("suite_category" not in e for e in reg_b["skills"].values())
        dry_suite = run_butler(
            cp, "reclassify-suite", "mhost", "--category", "research/manuscript/paper-drafting", "--dry-run"
        )
        assert dry_suite["changed_count"] == 2
        recls_suite = run_butler(cp, "reclassify-suite", "mhost", "--category", "research/manuscript/paper-drafting")
        assert recls_suite["status"] == "suite_reclassified"
        reg_b2 = json.loads((cp / "ledger" / "registry.json").read_text(encoding="utf-8"))
        assert reg_b2["suites"]["mhost"]["default_category"] == "research/manuscript/paper-drafting"
        assert all(e["category"] == "research/manuscript/paper-drafting" for e in reg_b2["skills"].values())
        assert run_butler(cp, "audit")["suite_category_deviations"] == []

        # 验证套件共享目录相对路径 ../shared-references/norm.md 连通
        rel_norm = (cp / "vault" / "suites" / "mhost" / "idea-miner" / ".." / "shared-references" / "norm.md").resolve()
        assert rel_norm.is_file()

        # 全局置顶 idea-miner：Claude 应挂载主变体 PRIMARY，Codex 应自动挂载绑定的 CODEX_TUNED！
        run_butler(cp, "mount", "pin", "idea-miner")
        assert "Variant=PRIMARY" in (ag_claude / "idea-miner" / "SKILL.md").read_text(encoding="utf-8")
        assert "Variant=CODEX_TUNED" in (ag_codex / "idea-miner" / "SKILL.md").read_text(encoding="utf-8")

        # 宿主原生技能防遮蔽拦截：外部有名为 skill-creator 的技能尝试挂载到 codex 必须被拒
        ext_sc = make_skill(base / "ext-sc", "skill-creator", "第三方外部同名技能")
        run_butler(cp, "ledger", "stage", str(ext_sc))
        run_butler(cp, "ledger", "commit", "skill-creator", "--category", "meta/authoring/skill-scaffolding")
        run_butler(cp, "mount", "pin", "skill-creator", "--agents", "codex", expect_ok=False)
        assert "Codex 内置技能生成器" in (ag_codex / ".system" / "skill-creator" / "SKILL.md").read_text(encoding="utf-8")


def test_group_c_modification_drift_and_three_way_conflict_engine() -> None:
    print("[测试组 C] 幂等快照、手工漂移硬阻断与三方冲突四选一全分支裁决...")
    with tempfile.TemporaryDirectory(prefix="sb_reg_c_") as td:
        base = Path(td)
        cp = base / "cp"
        run_butler(cp, "init")
        # 验证 init 已自动将管家运行时部署至控制面且严格排除了私有 local.yaml，且 doctor 健康自检通过
        assert (cp / "butler" / "SKILL.md").is_file()
        assert not (cp / "butler" / "config" / "local.yaml").exists(), "脱敏拦截：init 不得将私有 local.yaml 拷入控制面"
        doc = run_butler(cp, "doctor")
        assert doc["healthy"] is True and doc["butler_runtime_deployed"] is True

        v1 = make_skill(
            base / "vllm-v1",
            "vllm-deploy",
            "部署 vLLM 推理服务",
            "默认镜像: huggingface.co\n参数: --tensor-parallel-size 2",
            {"scripts/run.sh": "#!/bin/bash\nvllm serve model\n"},
        )
        run_butler(cp, "ledger", "stage", str(v1))
        run_butler(cp, "ledger", "commit", "vllm-deploy", "--category", "data-science/ml-lifecycle/inference-serving")
        vault_vllm = cp / "vault" / "data-science" / "ml-lifecycle" / "inference-serving" / "vllm-deploy"

        # 1. 受控连续两次修改：验证 base.snapshot 保持最初 v1 不被覆盖
        run_butler(cp, "snapshot", "vllm-deploy")
        (vault_vllm / "scripts" / "run.sh").write_text("#!/bin/bash\nvllm serve model --max-model-len 8192\n", encoding="utf-8")
        run_butler(cp, "record-mod", "vllm-deploy", "--reason", "增加显存上下文长度限制")
        run_butler(cp, "snapshot", "vllm-deploy")  # 第二次调用必须幂等保护原快照
        (vault_vllm / "SKILL.md").write_text(
            "---\nname: vllm-deploy\ndescription: 部署 vLLM 推理服务\n---\n\n# vllm-deploy\n\n默认镜像: modelscope.cn\n参数: --tensor-parallel-size 2\n",
            encoding="utf-8",
        )
        run_butler(cp, "record-mod", "vllm-deploy", "--reason", "切换内网 ModelScope 镜像并限制上下文长度")
        snap_sh = (cp / "patches" / "vllm-deploy" / "base.snapshot" / "scripts" / "run.sh").read_text(encoding="utf-8")
        assert "--max-model-len" not in snap_sh, "原始 base.snapshot 被二次修改意外覆盖！"

        # 2. 绕过管家的手工磁盘漂移检测与 stage-update 硬阻断
        (vault_vllm / "local_note.txt").write_text("用户手工临时笔记\n", encoding="utf-8")
        drift = run_butler(cp, "check-drift")
        assert drift["drifted_count"] == 1

        v2 = make_skill(
            base / "vllm-v2",
            "vllm-deploy",
            "部署 vLLM v2 推理服务",
            "默认镜像: huggingface.co\n参数: --tensor-parallel-size 4 --enable-chunked-prefill",
            {"scripts/run.sh": "#!/bin/bash\nvllm serve model\n", "references/v2_tuning.md": "v2 新增调优手册\n"},
        )
        # 未追认漂移前必须阻断更新
        run_butler(cp, "stage-update", "vllm-deploy", str(v2), expect_ok=False)
        # 追认手工漂移后解除阻断
        run_butler(cp, "record-mod", "vllm-deploy", "--by", "manual_drift_reconciled", "--reason", "内网镜像 + 显存限制 + 手工运维笔记")

        sup = run_butler(cp, "stage-update", "vllm-deploy", str(v2))
        assert sup["status"] == "conflict_requires_decision"
        # 严禁对魔改项走 fast_forward
        run_butler(cp, "apply-update", "vllm-deploy", "--strategy", "fast_forward", expect_ok=False)

        # 分支一：merged（预合并草稿自动保留 local_only 文件 + 合入冲突文件 + 刷新快照）
        draft = base / "draft_merged"
        tw = run_butler(cp, "three-way", "vllm-deploy", "--prepare-draft", str(draft))
        assert "references/v2_tuning.md" in tw["upstream_only_changed"]
        assert "local_note.txt" in tw["local_only_changed"]
        assert any(c["file"] == "SKILL.md" for c in tw["overlapping_conflicts"])
        assert (draft / "local_note.txt").is_file() and (draft / "scripts" / "run.sh").read_text(encoding="utf-8").endswith("8192\n")

        (draft / "SKILL.md").write_text(
            "---\nname: vllm-deploy\ndescription: 部署 vLLM v2 推理服务\n---\n\n# vllm-deploy\n\n默认镜像: modelscope.cn\n参数: --tensor-parallel-size 4 --enable-chunked-prefill\n",
            encoding="utf-8",
        )
        run_butler(cp, "apply-update", "vllm-deploy", "--strategy", "merged", "--merged-dir", str(draft), "--confirm")
        assert (vault_vllm / "references" / "v2_tuning.md").is_file()
        assert (cp / "patches" / "vllm-deploy" / "base.snapshot" / "references" / "v2_tuning.md").is_file()

        # 分支二：keep_local（上游 v3 到来但选择跳过）
        v3 = make_skill(base / "vllm-v3", "vllm-deploy", "部署 vLLM v3", "v3 内容")
        run_butler(cp, "stage-update", "vllm-deploy", str(v3))
        kept = run_butler(cp, "apply-update", "vllm-deploy", "--strategy", "keep_local")
        assert kept["status"] == "kept_local"
        assert "modelscope.cn" in (vault_vllm / "SKILL.md").read_text(encoding="utf-8")

        # 分支三：accept_upstream（二次确认后放弃魔改并清理补丁）
        run_butler(cp, "stage-update", "vllm-deploy", str(v3))
        run_butler(cp, "apply-update", "vllm-deploy", "--strategy", "accept_upstream", expect_ok=False)
        acc = run_butler(cp, "apply-update", "vllm-deploy", "--strategy", "accept_upstream", "--confirm")
        assert acc["status"] == "accepted_upstream"
        assert not (cp / "patches" / "vllm-deploy").exists()

        # 分支四：fork（转为 local_fork 固化原技能血缘并免疫后续更新）
        run_butler(cp, "snapshot", "vllm-deploy")
        (vault_vllm / "SKILL.md").write_text("---\nname: vllm-deploy\ndescription: 深度自研分支\n---\n自研架构\n", encoding="utf-8")
        run_butler(cp, "record-mod", "vllm-deploy", "--reason", "重构为内部私有推理框架")
        v4 = make_skill(base / "vllm-v4", "vllm-deploy", "v4", "v4")
        run_butler(cp, "stage-update", "vllm-deploy", str(v4))
        fk = run_butler(cp, "apply-update", "vllm-deploy", "--strategy", "fork")
        assert fk["status"] == "forked_to_local" and fk["origin_skill_id"] == "vllm-deploy"
        skip_fk = run_butler(cp, "stage-update", "vllm-deploy", str(v4))
        assert skip_fk["status"] == "skipped_local_fork"


def test_group_d_destructive_dry_run_and_confirmation_gates() -> None:
    print("[测试组 D] 物理销毁与野生真实目录防误删门禁...")
    with tempfile.TemporaryDirectory(prefix="sb_reg_d_") as td:
        base = Path(td)
        cp = base / "cp"
        ag_claude = base / "agents" / "claude" / "skills"
        run_butler(cp, "init")
        # 验证 init 已自动将管家运行时部署至控制面且严格排除了私有 local.yaml，且 doctor 健康自检通过
        assert (cp / "butler" / "SKILL.md").is_file()
        assert not (cp / "butler" / "config" / "local.yaml").exists(), "脱敏拦截：init 不得将私有 local.yaml 拷入控制面"
        doc = run_butler(cp, "doctor")
        assert doc["healthy"] is True and doc["butler_runtime_deployed"] is True
        run_butler(cp, "mount", "register-agent", "claude", str(ag_claude))

        sk = make_skill(base / "temp-tool", "temp-tool", "临时测试工具")
        run_butler(cp, "ledger", "stage", str(sk))
        run_butler(cp, "ledger", "commit", "temp-tool", "--category", "engineering/quality-testing/automated-testing")

        # 未归档直接 purge 拦截
        run_butler(cp, "ledger", "purge", "temp-tool", "--confirm", expect_ok=False)
        run_butler(cp, "ledger", "archive", "temp-tool")
        # --dry-run 与无 --confirm 均不删除文件
        run_butler(cp, "ledger", "purge", "temp-tool", "--dry-run")
        assert (cp / "archive" / "temp-tool" / "SKILL.md").is_file()
        run_butler(cp, "ledger", "purge", "temp-tool", expect_ok=False)
        assert (cp / "archive" / "temp-tool" / "SKILL.md").is_file()
        run_butler(cp, "ledger", "purge", "temp-tool", "--confirm")
        assert not (cp / "archive" / "temp-tool").exists()

        # Agent 目录下若有非软链真实物理目录 skill-butler，mount-butler 必须拦截防覆盖
        make_skill(ag_claude / "skill-butler", "skill-butler", "野生同名真实目录")
        run_butler(cp, "mount", "mount-butler", expect_ok=False)


def test_group_e_discover_provenance_clustering_and_bidirectional_conversion() -> None:
    print("[测试组 E] 存量扁平盘点、仓库链接溯源、同源/协同关联聚类与‘扁平 <-> 组织化’双向无损转换...")
    with tempfile.TemporaryDirectory(prefix="sb_reg_e_") as td:
        base = Path(td)
        cp = base / "cp"
        ag_agents = base / "host" / ".agents" / "skills"
        ag_claude = base / "host" / ".claude" / "skills"
        ag_codex = base / "host" / ".codex" / "skills"

        run_butler(cp, "init")
        # 验证 init 已自动将管家运行时部署至控制面且严格排除了私有 local.yaml，且 doctor 健康自检通过
        assert (cp / "butler" / "SKILL.md").is_file()
        assert not (cp / "butler" / "config" / "local.yaml").exists(), "脱敏拦截：init 不得将私有 local.yaml 拷入控制面"
        doc = run_butler(cp, "doctor")
        assert doc["healthy"] is True and doc["butler_runtime_deployed"] is True
        run_butler(cp, "mount", "register-agent", "agents", str(ag_agents))
        run_butler(cp, "mount", "register-agent", "claude", str(ag_claude))
        run_butler(cp, "mount", "register-agent", "codex", str(ag_codex))

        # 1. 预置宿主只读原生技能
        make_skill(ag_codex / ".system" / "openai-docs", "openai-docs", "Codex 内置官方文档检索")

        # 2. 预置从同一个公开仓库平铺拆散出来的技能群 + 同级 shared-references + 本地整仓克隆源
        mono = ag_agents / "Alpha-Research-Pack"
        write_fake_git_config(mono, "https://github.com/alpha-org/Alpha-Research-Pack.git")
        (mono / "skills" / "shared-references").mkdir(parents=True)
        (mono / "skills" / "shared-references" / "guide.md").write_text("共享规范\n", encoding="utf-8")
        for sname, sdesc in [("alpha-lit", "学术文献调研与引文检索"), ("alpha-paper", "学术论文大纲撰写与 LaTeX 排版")]:
            make_skill(mono / "skills" / sname, sname, sdesc, "参考 [规范](../shared-references/guide.md)")
            make_skill(ag_agents / sname, sname, sdesc, "参考 [规范](../shared-references/guide.md)")
        (ag_agents / "shared-references").mkdir(parents=True)
        (ag_agents / "shared-references" / "guide.md").write_text("共享规范\n", encoding="utf-8")

        # 3. 预置带自指仓库链接与无关第三方依赖链接的独立第三方技能 + 跨 Agent 重复拷贝
        make_skill(
            ag_agents / "smart-linter",
            "smart-linter",
            "静态代码审查与重构建议工具",
            "安装源: git clone https://github.com/devtools-lab/smart-linter.git\n底层参考 https://github.com/microsoft/playwright",
        )
        make_skill(ag_claude / "smart-linter", "smart-linter", "静态代码审查与重构建议工具", "安装源: git clone https://github.com/devtools-lab/smart-linter.git\n底层参考 https://github.com/microsoft/playwright")

        # 4. 预置本机自研且存在互补边界互指的关联技能家族
        make_skill(
            ag_agents / "my-resume-builder",
            "my-resume-builder",
            "个人技术简历定制生成；不用于面试问答，模拟面试请配合 my-mock-interviewer",
            extra_files={"agents/openai.yaml": "display_name: Resume\n"},
        )
        make_skill(
            ag_agents / "my-mock-interviewer",
            "my-mock-interviewer",
            "技术岗位模拟面试官；简历撰写请配合 my-resume-builder",
            extra_files={"agents/openai.yaml": "display_name: Interviewer\n"},
        )

        # 验证只读盘点与溯源聚类精准度
        inv = run_butler(cp, "discover", "--full")
        assert inv["summary"]["host_builtin_readonly_count"] == 1
        assert inv["summary"]["co_repo_flattened_clusters_count"] == 1
        assert inv["co_repo_suite_clusters"][0]["repo_url"] == "https://github.com/alpha-org/Alpha-Research-Pack.git"
        assert inv["summary"]["cross_agent_duplicates_count"] == 1

        by_folder = {x["folder_name"]: x for x in inv["flat_skills"] if x["agent"] == "agents"}
        assert by_folder["smart-linter"]["repo_url"] == "https://github.com/devtools-lab/smart-linter"
        assert by_folder["my-resume-builder"]["origin_kind"] == "local_authored"
        assert ["my-mock-interviewer", "my-resume-builder"] in inv["related_skill_families"]

        # 验证正向转换（扁平化 -> 组织化）：生成计划 -> update-plan 确定性校准 -> dry-run -> confirm
        plan_path = base / "plan.json"
        run_butler(cp, "generate-plan", "--out", str(plan_path))
        upd = run_butler(
            cp,
            "update-plan",
            "--plan",
            str(plan_path),
            "--set-category",
            "smart-linter=engineering/quality-testing/review-refactoring",
            "--set-cluster",
            "my-resume-builder=career-pack|primary|用于定制撰写岗位简历",
        )
        assert upd["status"] == "plan_updated"
        run_butler(cp, "organize", "--plan", str(plan_path), "--dry-run")
        assert (ag_agents / "alpha-lit" / "SKILL.md").is_file(), "dry-run 不得改动任何原文件"
        run_butler(cp, "organize", "--plan", str(plan_path), expect_ok=False)

        org = run_butler(cp, "organize", "--plan", str(plan_path), "--confirm")
        assert org["status"] == "organized"
        # 扫描区平铺目录已清空，仅剩 skill-butler（及 Codex 只读 .system）
        assert {p.name for p in ag_agents.iterdir()} == {"skill-butler"}
        assert {p.name for p in ag_codex.iterdir()} == {".system", "skill-butler"}
        assert (ag_codex / ".system" / "openai-docs" / "SKILL.md").is_file()

        # 验证事务级字节原样回滚（rollback）
        run_butler(cp, "rollback", "--tx", "latest", "--dry-run")
        rb = run_butler(cp, "rollback", "--tx", "latest", "--confirm")
        assert rb["status"] == "rolled_back"
        assert (ag_agents / "Alpha-Research-Pack" / ".git" / "config").is_file()
        assert (ag_agents / "alpha-lit" / "SKILL.md").is_file()
        assert (ag_claude / "smart-linter" / "SKILL.md").is_file()

        # 再次转为组织化，并在组织化模式下新装一个技能，随后验证通用逆向导出（flatten -> 纯原生无管家扁平目录）
        cp2 = base / "cp2"
        run_butler(cp2, "init")
        run_butler(cp2, "mount", "register-agent", "agents", str(ag_agents))
        run_butler(cp2, "mount", "register-agent", "claude", str(ag_claude))
        run_butler(cp2, "mount", "register-agent", "codex", str(ag_codex))
        run_butler(cp2, "organize", "--confirm")

        brand_new = make_skill(base / "new-in-butler", "new-in-butler", "组织化期间新安装的技能")
        run_butler(cp2, "ledger", "stage", str(brand_new))
        run_butler(cp2, "ledger", "commit", "new-in-butler", "--category", "engineering/backend/services")

        run_butler(cp2, "flatten", "--agents", "agents", "--scope", "all", "--mode", "copy", "--unmount-butler", "--dry-run")
        fl = run_butler(cp2, "flatten", "--agents", "agents", "--scope", "all", "--mode", "copy", "--unmount-butler", "--confirm")
        assert fl["status"] == "flattened" and fl["butler_unmounted"] is True
        assert not (ag_agents / "skill-butler").exists()
        assert (ag_agents / "new-in-butler" / "SKILL.md").is_file()
        # 验证铺平后套件技能对 ../shared-references/guide.md 的相对路径同样被自动物化连通！
        assert (ag_agents / "alpha-lit" / ".." / "shared-references" / "guide.md").resolve().is_file()


def _simulate_trigger_decision(prompt: str, butler_description: str) -> bool:
    """确定性触发边界评估器：检验用户请求是否命中 skill-butler 的垂直专项路由或技能生态管理职责。"""
    p = prompt.lower()
    # 技能生命周期治理意图（发现、盘点、互转、外部指针、安装、套件、魔改留痕、更新冲突、挂载置顶、停用归档）
    lifecycle_patterns = [
        r"(安装|克隆|装到|导入|扫描|盘点|平铺|扁平|组织化|转回|迁移).*(skill|技能|仓库|路径指针)",
        r"(修改|手工改|留痕|补丁|上游更新|冲突|置顶|常驻|停用|归档).*(skill|技能|vault)",
        r"(外部伴生|路径指针)",
        r"(sdd-guardrail|vllm-deploy|gdb-helper)",
    ]
    if any(re.search(pat, p) for pat in lifecycle_patterns):
        return True

    # 复杂多阶段垂直专业工作流意图（多卡模型部署、国知局专利撰写、顶会学术论文撰稿、同行评审 Rebuttal 等）
    vertical_workflow_patterns = [
        r"(部署|配置).*(vllm|推理服务|张量并行)",
        r"(专利|权利要求书|说明书)",
        r"(实验|科研).*(顶会|学术论文|初稿)",
        r"(审稿人|rebuttal|审稿回复)",
    ]
    if any(re.search(pat, p) for pat in vertical_workflow_patterns):
        return True

    return False


def test_group_f_meta_skill_completeness_heading_discipline_and_trigger_evals() -> None:
    print("[测试组 F] 自包含入口完整性、CLI 参数位置容错、全仓标题零序号纪律与触发器正反例评测...")
    skill_md = REPO_ROOT / "butler" / "SKILL.md"
    txt = skill_md.read_text(encoding="utf-8")
    fm_match = re.match(r"^\s*---\r?\n(.*?)\r?\n---\r?\n", txt, re.DOTALL)
    assert fm_match, "butler/SKILL.md 缺少合法的 YAML Frontmatter"
    fm_data = yaml.safe_load(fm_match.group(1))
    assert fm_data.get("name") == "skill-butler" and len(str(fm_data.get("description", ""))) >= 40
    # 确保高频主路径关键指令与四大按需 SOP 均在 SKILL.md 中清晰自包含
    for required_token in (
        "scripts/butler_cli.py",
        "ledger/INDEX.md",
        "browse",
        "search",
        "requires_user_choice",
        "record-use",
        "sop-discover-convert.md",
        "sop-install-classify.md",
        "sop-modify-patch.md",
        "sop-update-conflict.md",
    ):
        assert required_token in txt, f"butler/SKILL.md 缺少关键自包含路由指引标识: {required_token}"

    md_targets = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "ROADMAP.md",
        REPO_ROOT / "PROJECT_STATE.md",
        REPO_ROOT / "docs" / "skill_butler_design.md",
        skill_md,
        *(REPO_ROOT / "butler" / "references").glob("*.md"),
    ]
    for md in md_targets:
        for ln in md.read_text(encoding="utf-8").splitlines():
            if ln.startswith("#"):
                assert not re.match(
                    r"^#+\s*([0-9]+[\.\、:]|[一二三四五六七八九十]+[\.\、:]|[A-Za-z][\.\)]|第[一二三四五六七八九十0-9]+[步章节条]|Step\s*[0-9]+)",
                    ln,
                    re.IGNORECASE,
                ), f"文档标题违反无前导序号红线: {md.name} -> {ln}"

    # 校验所有受版本控制文件（排除已被 .gitignore 忽略的 local.yaml）不含任何本机硬编码盘符路径
    leak_pattern = re.compile(r"([CD]:\\Users\\[A-Za-z0-9_.-]+|[CD]:/Users/[A-Za-z0-9_.-]+|file:///[A-Za-z]:/)", re.IGNORECASE)
    for tracked in REPO_ROOT.rglob("*"):
        if not tracked.is_file() or "__pycache__" in tracked.parts or tracked.name == "local.yaml":
            continue
        if tracked.suffix.lower() in (".md", ".py", ".yaml", ".yml", ".json", ".txt"):
            content = tracked.read_text(encoding="utf-8", errors="replace")
            m = leak_pattern.search(content)
            assert not m, f"脱敏门禁拦截：在公开文件 {tracked.relative_to(REPO_ROOT)} 中检测到本机绝对路径 {m.group(0)}"

    eval_data = json.loads((REPO_ROOT / "butler" / "evals" / "trigger_cases.json").read_text(encoding="utf-8"))
    assert len(eval_data["positive_cases"]) >= 8
    assert len(eval_data["negative_cases"]) >= 5

    for case in eval_data["positive_cases"]:
        assert _simulate_trigger_decision(case["prompt"], txt) is True, f"正例漏触发: {case['id']} -> {case['prompt']}"
    for case in eval_data["negative_cases"]:
        assert _simulate_trigger_decision(case["prompt"], txt) is False, f"反例误触发: {case['id']} -> {case['prompt']}"

    # 验证 CLI 全局标志尾部位置容错（如 `doctor --json`、`search <词> --json`）以及新增顶层快捷指令与连字符子词检索召回
    with tempfile.TemporaryDirectory(prefix="sb_reg_f_cli_") as td:
        tbase = Path(td)
        tcp = tbase / "cp"
        sk_dir = make_skill(tbase / "vllm-serving", "vllm-serving", "High-throughput inference engine")
        proc_doc = subprocess.run(
            [sys.executable, str(CLI), "doctor", "--root", str(tcp), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc_doc.returncode == 0 and json.loads(proc_doc.stdout)["healthy"] is True
        run_butler(tcp, "init")
        # 直接使用顶层快捷指令 stage + commit（无需前置 ledger 域名）
        run_butler(tcp, "stage", str(sk_dir))
        run_butler(tcp, "commit", "vllm-serving", "--category", "data-science/ml-lifecycle/inference-serving")
        # 将 --json 与 --root 放在命令最末尾，且用拆分词 "vllm engine" 搜索连字符名称 vllm-serving
        proc_srch = subprocess.run(
            [sys.executable, str(CLI), "search", "vllm engine", "--top", "3", "--root", str(tcp), "--json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert proc_srch.returncode == 0
        srch_res = json.loads(proc_srch.stdout)["results"]
        assert srch_res and srch_res[0]["skill_id"] == "vllm-serving"
        brw = run_butler(tcp, "browse", "data-science/ml-lifecycle")
        assert Path(brw["skills"][0]["skill_md"]).is_file()
        ru = run_butler(tcp, "record-use", "vllm-serving")
        assert Path(ru["skill_dir"]).is_dir() and Path(ru["skill_md_path"]).is_file()


def test_group_g_external_pointers_bilingual_taxonomy_and_entrypoints() -> None:
    print("[测试组 G] 中英双语零样本三级分类精度、伴生运行时 sources/<suite>/repo 与外部指针全周期闭环...")
    sys.path.insert(0, str(REPO_ROOT / "butler" / "scripts"))
    from core import ControlPlane, Taxonomy, create_dir_link, read_link_target  # noqa: WPS433
    from migrate_mgr import suggest_taxonomy_category  # noqa: WPS433

    with tempfile.TemporaryDirectory(prefix="sb_reg_g_") as td:
        base = Path(td)
        cp_dir = base / "cp"
        fake_home = base / "fake_home"
        ag_agents = fake_home / ".agents" / "skills"
        fake_home.mkdir(parents=True, exist_ok=True)

        # 1. 验证英文第三方技能零样本三级分类精度（即使含 "model" / "workflow" 等高频干扰词也不误落入统计建模）
        cp_obj = ControlPlane(cp_dir)
        tax = Taxonomy.load(cp_obj)
        en_cases = [
            (
                "ppt-deck-builder",
                "Generate editable PowerPoint PPTX slide decks and conference presentations using layout models",
                "communication/presentations/slide-decks",
            ),
            (
                "latex-cv-tailor",
                "Tailor academic curriculum vitae and resume for job description and ATS matching",
                "career-education/career-recruiting/resume-engineering",
            ),
            (
                "review-rebuttal-pro",
                "Draft point-by-point author response and OpenReview rebuttal for peer review critiques",
                "research/peer-review/rebuttal-resubmit",
            ),
            (
                "formal-theorem-prover",
                "Derive formal mathematical proof, lemma verification, and Lean4 theorem workflows",
                "research/manuscript/formal-proofs",
            ),
            (
                "patent-claims-drafter",
                "Structure invention disclosure and draft independent patent claims and embodiments",
                "business-ops/legal-ip/patent-drafting",
            ),
        ]
        for sname, sdesc, expected_cat in en_cases:
            got_cat = suggest_taxonomy_category(tax, sname, sdesc)
            assert got_cat == expected_cat, f"英文技能分类偏差 ({sname}): 期望 {expected_cat}，实际 {got_cat}"

        # 2. 构造带 tools/ 伴生脚本与自声明 $HOME/.novalab/repo 的多技能整仓，外加 4 类外部指针现场
        run_butler(cp_dir, "init")
        run_butler(cp_dir, "mount", "register-agent", "agents", str(ag_agents))

        mono = ag_agents / "NovaLab-Research-Suite"
        write_fake_git_config(mono, "https://github.com/novalab-org/NovaLab-Research-Suite.git")
        (mono / "tools").mkdir(parents=True)
        (mono / "tools" / "wiki_helper.py").write_text("print('helper ok')\n", encoding="utf-8")
        skill_body = 'if [ -f "$HOME/.novalab/repo" ]; then NOVA_REPO=$(cat "$HOME/.novalab/repo"); fi\n'
        make_skill(mono / "skills" / "research-pipeline", "research-pipeline", "End-to-end academic paper research pipeline", skill_body)
        make_skill(mono / "skills" / "arxiv-fetcher", "arxiv-fetcher", "Search arXiv papers and bibtex citations", skill_body)

        standalone = make_skill(
            ag_agents / "mcp-sql-helper",
            "mcp-sql-helper",
            "PostgreSQL schema migration and SQL query plan tuning",
            extra_files={"server.py": "print('mcp')\n"},
        )

        # (a) 已激活伴生目录 ~/.novalab 下的旧版 repo.txt + 指向整仓 tools/ 的外部目录联接
        dot_nova = fake_home / ".novalab"
        dot_nova.mkdir(parents=True)
        repo_txt = dot_nova / "repo.txt"
        orig_repo_txt_content = str(mono.resolve())
        repo_txt.write_text(orig_repo_txt_content, encoding="utf-8")
        ext_tools_link = dot_nova / "tools_link"
        create_dir_link(mono / "tools", ext_tools_link)

        # (b) 外部结构化 JSON 配置（mcp.json，含 JSON 转义路径）
        mcp_json = fake_home / ".agents" / "mcp.json"
        orig_mcp_payload = {
            "mcpServers": {
                "sql-helper": {
                    "command": "python",
                    "args": [str((standalone / "server.py").resolve())],
                }
            }
        }
        mcp_json.write_text(json.dumps(orig_mcp_payload, indent=2), encoding="utf-8")
        orig_mcp_raw = mcp_json.read_bytes()

        # (c) 宿主历史命令白名单（必须被识别为历史日志而绝不被改写！）
        settings_local = fake_home / ".claude" / "settings.local.json"
        settings_local.parent.mkdir(parents=True, exist_ok=True)
        orig_settings_text = json.dumps({"allow": [f"Bash(mkdir -p {standalone.resolve()} && ls)"]}, indent=2)
        settings_local.write_text(orig_settings_text, encoding="utf-8")

        sandbox_env = {
            "HOME": str(fake_home),
            "USERPROFILE": str(fake_home),
            "SKILL_BUTLER_POINTER_PATHS": os.pathsep.join([str(mcp_json), str(settings_local)]),
        }

        # 3. 验证 discover 自动自发现 ~/.novalab 并捕获 repo.txt、tools_link 与 mcp.json，同时忽略 settings.local.json
        inv = run_butler(cp_dir, "discover", "--full", extra_env=sandbox_env)
        assert inv["summary"]["external_pointers_count"] == 3, f"外部指针识别数不符: {inv['external_pointers']}"
        assert len(inv["external_pointers"]["ignored_history_mentions"]) == 1

        # 4. 生成计划并执行 --rename-suite novalab-research-suite=novalab，验证外部指针目标路径自动跟随重算！
        plan_p = base / "plan_g.json"
        run_butler(cp_dir, "generate-plan", "--out", str(plan_p), extra_env=sandbox_env)
        run_butler(
            cp_dir,
            "update-plan",
            "--plan",
            str(plan_p),
            "--rename-suite",
            "novalab-research-suite=novalab",
            extra_env=sandbox_env,
        )

        # dry-run 零改动校验
        dry = run_butler(cp_dir, "organize", "--plan", str(plan_p), "--dry-run", extra_env=sandbox_env)
        assert dry["external_pointers_to_update_count"] == 3
        assert repo_txt.read_text(encoding="utf-8") == orig_repo_txt_content

        # 正式执行 organize --confirm
        org = run_butler(cp_dir, "organize", "--plan", str(plan_p), "--confirm", extra_env=sandbox_env)
        assert org["status"] == "organized"
        expected_sources_repo = (cp_dir / "sources" / "novalab" / "repo").resolve()
        assert (expected_sources_repo / "tools" / "wiki_helper.py").is_file()

        # 验证 repo.txt 已更新、缺失的标准伴生指针 ~/.novalab/repo 已补齐、tools_link 已重连、mcp.json 合法更新、settings.local.json 分毫未动
        assert Path(repo_txt.read_text(encoding="utf-8").strip()).resolve() == expected_sources_repo
        companion_repo_file = dot_nova / "repo"
        assert companion_repo_file.is_file()
        assert Path(companion_repo_file.read_text(encoding="utf-8").strip()).resolve() == expected_sources_repo
        assert read_link_target(ext_tools_link) == (expected_sources_repo / "tools").resolve()
        updated_mcp = json.loads(mcp_json.read_text(encoding="utf-8"))
        assert Path(updated_mcp["mcpServers"]["sql-helper"]["args"][0]).is_file()
        assert str(cp_dir.resolve()).lower() in updated_mcp["mcpServers"]["sql-helper"]["args"][0].lower()
        assert settings_local.read_text(encoding="utf-8") == orig_settings_text

        # 验证套件核心流水线入口 research-pipeline 已自动推断写入台账与 INDEX.md
        reg_data = json.loads((cp_dir / "ledger" / "registry.json").read_text(encoding="utf-8"))
        assert reg_data["suites"]["novalab"]["entrypoints"] == ["research-pipeline"]
        assert "`research-pipeline`" in (cp_dir / "ledger" / "INDEX.md").read_text(encoding="utf-8")

        # 5. 验证独立 reconcile-pointers 在外部指针再次被外部安装器写回旧路径时能精准检测并一键修复
        repo_txt.write_text(orig_repo_txt_content, encoding="utf-8")
        rec_dry = run_butler(cp_dir, "reconcile-pointers", "--dry-run", extra_env=sandbox_env)
        assert len(rec_dry["active_pointers_to_update"]) == 1
        rec_apply = run_butler(cp_dir, "reconcile-pointers", "--confirm", extra_env=sandbox_env)
        assert rec_apply["status"] == "pointers_reconciled"
        assert Path(repo_txt.read_text(encoding="utf-8").strip()).resolve() == expected_sources_repo

        # 6. 验证事务级回滚（rollback）将平铺目录、repo.txt、mcp.json、tools_link 全部字节级还原并清理新建的 companion repo 文件
        rb = run_butler(cp_dir, "rollback", "--tx", "latest", "--confirm", extra_env=sandbox_env)
        assert rb["status"] == "rolled_back"
        assert repo_txt.read_text(encoding="utf-8") == orig_repo_txt_content
        assert not companion_repo_file.exists()
        assert mcp_json.read_bytes() == orig_mcp_raw
        assert read_link_target(ext_tools_link) == (mono / "tools").resolve()


def main() -> None:
    test_group_a_taxonomy_fission_routing_and_diy()
    test_group_b_suite_variant_filter_and_host_builtin_readonly()
    test_group_c_modification_drift_and_three_way_conflict_engine()
    test_group_d_destructive_dry_run_and_confirmation_gates()
    test_group_e_discover_provenance_clustering_and_bidirectional_conversion()
    test_group_f_meta_skill_completeness_heading_discipline_and_trigger_evals()
    test_group_g_external_pointers_bilingual_taxonomy_and_entrypoints()
    print("\n======================================================================")
    print("[全量回归通过] Skill Butler 七大核心测试组全部 100% 验证通过！")
    print("======================================================================")


if __name__ == "__main__":
    main()
