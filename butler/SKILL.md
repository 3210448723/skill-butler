---
name: skill-butler
description: 本地 Agent Skill 总管家、控制面与隔离库按需路由入口。本机绝大多数垂直领域专项技能（涵盖学术调研、论文与数理证明撰写、同行评审与 Rebuttal、专利法务、求职简历与模拟面试、演示文稿与技术绘图、模型部署与算力调度、软件工程规约等）均物理隔离收纳于此而非平铺挂载；当用户任务超出当前已挂载常驻技能覆盖范围需检索专业技能，或要求盘点本机存量技能、扁平与组织化互转、校准外部路径指针、安装归类、管理套件、魔改留痕、更新冲突裁决、置顶挂载及停用归档时触发。
---

# Skill Butler 本地技能控制面与渐进式路由总入口

本技能是本地隔离技能库（默认位于 `~/.skill-butler/`，可由 `config/local.yaml` 或 `--root` 指定）的唯一总控代理。

## 脚本定位与命令行调用约定

- **基准目录定位**：设 `<butler_dir>` 为**当前所读取 `SKILL.md` 文件所在的物理目录**（若通过宿主软链读取，其目标或同级目录内即包含 `scripts/` 与 `references/`）。
- **统一总入口**：所有台账查询、检索路由与生命周期变更一律通过确定性 CLI 总入口执行（`--json` 与 `--root` 放在命令前后均可），**严禁手工编辑 `registry.json`、`modifications.yaml` 或 `migration_plan.json`**：
  ```bash
  python "<butler_dir>/scripts/butler_cli.py" --json <子命令> [参数...]
  ```
- **冷启动检测**：若控制面尚未初始化（或找不到 `ledger/INDEX.md`），先运行 `python "<butler_dir>/scripts/butler_cli.py" --json doctor` 核查状态；若 `control_plane_initialized` 为 `false`，立即读取同目录下的 `references/sop-discover-convert.md` 按分步交互规程引导用户盘点纳管，未经确认不得改动任何宿主目录。

---

## 日常垂直技能渐进式检索与调用工作流（高频主路径）

当用户提出垂直领域专业任务、需要从隔离库中寻找并调用合适技能时，直接按以下四步闭环执行（无需额外翻阅 `references/`）：

- **查看全局二级骨架**：先读取控制面下的 `ledger/INDEX.md`（或运行不带参数的 `butler_cli.py browse`），快速定位最匹配的**成套技能集（`suite:<suite_id>`）**或**二级功能类目（`<L1>/<L2>`）**。切勿在未检索前盲目遍历 `vault/` 文件夹。
- **局部钻取或关键词检索**：按需执行以下任一命令获取三级分类明细与候选评分：
  ```bash
  python "<butler_dir>/scripts/butler_cli.py" --json browse "<L1/L2 或 suite:suite_id>"
  python "<butler_dir>/scripts/butler_cli.py" --json search "<核心领域关键词>" --top 5
  ```
  - 若检索结果为空或明显与当前任务无关，直接使用通用能力完成用户请求，切勿强行套用不相关技能。
- **同簇多路线必问消歧（强制协议）**：检查命中技能的 `requires_user_choice` 字段：
  - 若 `requires_user_choice: true`（表明该 `conflict_group` 下存在 $\ge 2$ 条非弃用的活跃路线，详见返回结果中的 `cluster_routes`），**严禁擅自替用户独断，也严禁把多个候选技能的 `SKILL.md` 同时读入上下文**！
  - 必须先用**简明的一句话**向用户对比展示各活跃路线的适用边界（`routing_hint`），明确指出推荐首选（`recommended: true`）及推荐理由，请用户拍板选择。
- **登记调用并加载唯一目标正文**：对唯一命中的技能（或用户在同簇中选定的技能）执行记次并获取真实物理路径：
  ```bash
  python "<butler_dir>/scripts/butler_cli.py" --json record-use "<skill_id>"
  ```
  - 仅读取返回的 `skill_md_path` 单个文件并严格遵循该技能的工作流执行。若返回结果附带 `suite_shared_dirs` 或 `suite_canonical_repo_path`，说明该技能所属套件具备共享参考文档（如 `../shared-references/`）或伴生工具树（如 `sources/<suite>/repo/tools/`），按技能内部指引正常调用即可。

---

## 技能生态全生命周期治理分发矩阵（低频管理路径）

当用户意图涉及技能库本身的盘点迁移、安装归类、魔改留痕、上游更新或挂载配置时，**必须先按需读取对应的单篇 `references/sop-*.md` 规程文件**，再调用确定性命令：

| 管理场景与用户意图 | 必读 SOP 手册（相对 `<butler_dir>`） | 核心 CLI 子命令与快捷入口 |
| :--- | :--- | :--- |
| **存量平铺技能盘点、公开仓溯源、扁平 $\leftrightarrow$ 组织化双向互转、外部路径指针同步修复** | `references/sop-discover-convert.md` | `doctor` / `discover` / `generate-plan` / `update-plan` / `organize` / `reconcile-pointers` / `flatten` / `rollback` |
| **新技能暂存准入、多级分类/动态建类裂变、多宿主套件主变体筛选导入（Suite Variant Filter）** | `references/sop-install-classify.md` | `inspect` / `stage` / `commit` / `abort` / `import-suite` / `register-suite` / `add-category` / `reclassify` / `reclassify-suite` |
| **修改已纳管第三方技能前置快照、Unified Diff 补丁生成、手工磁盘漂移巡检与追认** | `references/sop-modify-patch.md` | `check-drift` / `snapshot` / `gen-patch` / `record-mod` |
| **上游新版拉取预检、三方冲突分析、预合并草稿生成与四选一更新裁决（含 `fork` 血缘固化）** | `references/sop-update-conflict.md` | `stage-update` / `three-way` / `apply-update` |
| **双轨常驻挂载（`always_on` 横切守卫 / `pinned` 高频工具）、单 Agent DIY 覆盖、停用归档与冷热审计** | 无需额外手册（涉及物理清理时遵守门禁） | `status` / `pin` / `unpin` / `diy` / `sync-mounts` / `audit` / `archive` / `restore` / `purge` |

---

## 不可妥协的系统安全红线

- **物理隔离不变量**：严禁将任何新下载或自研的普通技能直接写入 `~/.agents/skills/`、`~/.claude/skills/`、`~/.codex/skills/` 等宿主扫描区；一切新增资产必须经 `stage` + `commit` 或 `import-suite` 归入隔离控制面 `vault/`。
- **宿主内置原生技能绝对只读**：各宿主内置目录（如 `.system/`、`.builtin/`、`builtin/skills/`）中的原生技能已经过宿主深度适配调优，永久只读保留，严禁修改、迁移、删除，且严禁挂载同名外部软链遮蔽。
- **魔改零静默覆盖**：修改任何受管外部技能前必须先调 `snapshot` 锁定原始上游基准，改后调 `record-mod` 登记原因；遇到未追认磁盘漂移或 `locally_modified` 冲突时严禁强行覆盖。
- **高危操作双门禁**：凡执行批量结构转换（`organize`、`flatten`、`rollback`）、外部指针改写（`reconcile-pointers`）、物理销毁（`purge`）及覆盖本地魔改（`apply-update --strategy accept_upstream | merged`），**必须先加 `--dry-run` 向用户完整展示受影响路径与风险预览，获得用户明确回复确认后，方可附加 `--confirm` 正式执行**。
