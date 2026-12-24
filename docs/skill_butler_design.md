# Skill Butler（Meta-Skill）架构设计规范

| 属性 | 内容 |
| :--- | :--- |
| **文档标识** | RFC-001 / Skill-Butler-Architecture |
| **版本与状态** | v2.5（涵盖双语三级分类裂变、套件主变体与伴生运行时留存、外部路径指针闭环治理、宿主原生只读保护与存量扁平双向互转） |
| **核心定位** | 本地 Agent Skill 生态的**代理（Proxy）、管家（Butler）与控制面（Control Plane）** |
| **兼容范围** | 遵循 Agent Skills 开放规范的主流 Agent（Claude Code、Codex、Cursor、Antigravity、OpenCode 等） |

---

## 背景、问题陈述与目标边界

### 问题陈述

随着个人及团队本地积累的 Agent Skills 数量从个位数增长至百级甚至千级，原生“平铺目录 + 静态加载”模式暴露出七大结构性痛点：

- **上下文爆炸（Context Bloat）**：所有 Skill 的 YAML Frontmatter 在会话启动时被全量扫描注入，消耗大量 Token 并引发语义重叠与误触发。
- **存量资产黑盒与血缘断裂（Legacy Flat Disorder & Lost Provenance）**：本机往往已平铺安装了大量历史 Skill，混杂着宿主自带原生技能、从同一公开仓库拆散拷入的关联技能群以及个人自研技能，缺乏自动溯源公开仓库链接与“扁平态 ⇄ 组织态”自由双向切换手段。
- **分类失序与过拟合（Taxonomy Decay & Overfitting）**：缺乏通用、规范的多级分类体系，或仅按局部存量短视建类，当某类增长到数十个以上时无法有序裂变；同时，自带分类甚至打包了多套宿主变体（如 `skills/` 与 `skills-codex/`）的成套技能集若被盲目全量导入，会瞬间引爆多倍同名冲突。
- **常驻与多端个性化失衡（Residency & Multi-Agent Dilemma）**：未能区分“贯穿 Agent 各阶段被动生效的横切型守卫技能”、“阶段高频工具技能”与“低频场景专用技能”；不同 Agent 既需要默认共享统一技能基线，又需要按宿主特性单独 DIY 的弹性。
- **宿主内置资产误伤风险（Host Built-in Fragility）**：各宿主内置目录（如 `.system/`、`builtin/`）中的原生技能已经过宿主深度适配调优，若外部工具越权修改或以同名软链遮蔽，将引发预期外后果。
- **更新与魔改互斥（Update vs. Customization Dilemma）**：第三方 Skill 一旦经本地定制修改，上游更新极易静默覆盖用户心血或合并困难。
- **长尾路由失控（Long-Tail Collisions）**：异源同名 Skill、多路线相似 Skill 簇、受控元技能（Meta-Skills）以及派生自上游原技能的本地 Fork 变体缺乏统一命名空间、溯源血缘与交互式消歧协议。

### 设计目标

- **极致上下文节制与四层渐进式披露**：默认扫描面仅保留 `skill-butler`（会话启动仅注入精炼的 Frontmatter 触发描述，激活后提供一步到位的自包含路由指令并将复杂治理分流至按需 SOP）、极少数横切常驻技能（`always_on`）与高频置顶技能（`pinned`）；其余资产按“常驻层 $\to$ 二级汇聚与套件骨架层 $\to$ 三级+局部消歧层 $\to$ 技能正文层”四级按需披露。
- **存量扁平盘点溯源与双向无损互转**：自动区分宿主自带原生技能、第三方公开仓库技能（多维推断 `repo_url`）与本机自研技能，自动聚类原本同属一个公开仓库或存在协同互指关系的关联技能群，并提供事务级安全的 `organize`（扁平 $\to$ 组织化）、`flatten`（组织化 $\to$ 扁平）与 `rollback`（字节级原样回滚）双向转换引擎。
- **预设三级通用分类与 30+ 动态裂变**：内置十大通用领域预设三级深度（`<L1>/<L2>/<L3>`）规范树，支持命令行 `add-category` 动态注册新子类；独立技能分类节点直属达 `30+` 自动触发分类裂变建议（套件成员默认豁免），并支持结构化 `tags` 与 `conflict_group` 进阶自定义细分。
- **成套技能集优先与主变体筛选（Suite Variant Filter）**：多技能仓库优先以 `vault/suites/<suite-id>/` 自成一类纳管；遇到多宿主平行变体目录时，仅激活一套主变体进入 `catalog.json`，其余变体留存 `sources/<suite-id>/` 备查（或按宿主绑定）。
- **全局共享基线 + 单宿主按需 DIY + 配置隐私脱敏**：默认所有受管 Agent 共享同一套常驻配置，支持单 Agent 通过 `diy` 独立增删挂载；公共默认配置与个人本地路径/偏好通过 `butler.default.yaml` 与 `.gitignore` 隔离的 `local.yaml` 分层解耦。
- **魔改规范留痕与三方冲突四选一裁决**：前置快照、Unified Diff 补丁与语义原因留痕，上游更新自动阻断对魔改及未追认手工漂移项的覆盖，提供清晰的三方对比与四选一裁决。

---

## 核心设计哲学与系统不变量

Skill Butler 严格遵守以下六条不可违背的系统不变量：

- **物理隔离不变量（Isolation Invariant）**：在组织化形态下，除 `butler` 自身、全局共享常驻项（`always_on` / `pinned`）及单 Agent 显式 DIY 追加项外，任何受管技能**绝不**直接暴露在 Agent 默认扫描目录中。
- **宿主原生只读保护不变量（Host Built-in Read-Only Invariant）**：宿主 Agent 内置的原生技能（如 `.system/`、`builtin/skills/`）必须**永久只读保留**，严禁管家修改、迁移、卸载，且严禁在对应宿主目录下挂载与内置原生技能同名的外部软链造成遮蔽。
- **单一事实来源不变量（SSOT Invariant）**：`ledger/registry.json`、`ledger/modifications.yaml`、`ledger/taxonomy.yaml` 与 `ledger/agents.json` 是系统唯一权威状态源；`catalog.json`、`INDEX.md` 与 `ledger/views/*.md` 均为可随时无损重建的派生视图。
- **确定性下沉不变量（Determinism Invariant）**：凡涉及文件移动、目录哈希、软链/Junction 挂载、分类树扩展、存量溯源聚类、双向转换、Diff 生成与 JSON/YAML 读写的确定性操作，**必须**由本地脚本原子执行；LLM 严禁手工拼接台账文件。
- **魔改零静默覆盖不变量（No-Silent-Overwrite Invariant）**：任何处于 `locally_modified` 状态或存在未追认磁盘哈希漂移（Drift）的技能，在执行上游更新时**必须阻断自动覆盖**，强制进入人工裁决流。
- **破坏性操作门禁不变量（Destructive Gate Invariant）**：停用默认执行软删除（`archive/`）；物理销毁（`purge`）、放弃魔改覆盖（`accept_upstream`）、三方合并落盘（`merged`）及扁平与组织化双向批量转换（`organize / flatten / rollback`），必须支持 `--dry-run` 预览完整受影响路径并获得人工显式二次确认。

---

## 存量扁平技能溯源聚类与双向无损转换架构

### 三类身份识别与多层公开仓库溯源链

`migrate_mgr.py discover` 对本机所有受管 Agent 目录执行纯只读取证，将存量项精准划分为三类：

- **宿主自带原生技能（`host_builtin`）**：位于 `.system/`、`.builtin/` 或宿主 `builtin/skills/` 下，标记 `readonly_preserve`，在一切迁移与转换中保持只读不动。
- **第三方外部技能（`third_party`）**：按优先级通过多层证据链自动还原公开仓库链接（`repo_url`）：
  - 直接 `.git/config` 远程 `origin` 解析（含 worktree `gitdir` 兼容）；
  - 软链/NTFS Junction 真实目标向上回溯父级 `.git` 仓库；
  - 与本地同目录或关联克隆的多技能整仓（Monorepo）子技能目录哈希及路径匹配（同时自动检测平铺副本是否相对原仓发生本地魔改漂移）；
- **包管理与溯源清单解析**（`*provenance*.json`、`.skill-lock.json`、`package.json`、`plugin.json`）；
  - **文档内自指仓库 URL 相关性评分器**（要求仓库名与技能名或核心词干精准匹配，自动剔除正文中提及的无关第三方依赖库链接）；
  - **可选在线检索与防张冠李戴校验**（`--probe-remote` 按需调用 GitHub 公开仓库搜索 API，并自动比对远程描述/语种与本地技能的一致性：仅名字撞车但描述无交集的候选显式标记为 `candidate_remote_unverified`，防止同名异义仓库被盲目自动绑定），以及读取本地私有 `local.yaml` 中的 `custom_repo_mappings`。
- **本机自研/个人定制技能（`local_authored`）**：无外部公开仓库证据且具备本地脚手架特征（如 `agents/openai.yaml`）的个人资产。

### 外部路径指针与伴生运行时治理（External Pointer & Companion Runtime Governance）

真实生态中的复杂技能与多技能套件并非孤立存在，常见两类外部路径耦合：
- **套件伴生工具全局指针**：如多技能科研/工程套件在 `$HOME/.<tool>/repo` 或 `$HOME/.<tool>/repo.txt` 中记录原克隆仓根目录，以在运行时跨目录寻址 `$REPO_ROOT/tools/*.py` 或 `$REPO_ROOT/skills/<name>/scripts/*`。
- **宿主外围配置文件与外部软链**：如 `mcp.json`、`config.toml`、`settings.json`、Shell 启动脚本或外部目录联接指向了原平铺目录中的脚本路径。

为避免技能迁入隔离控制面后导致外部指针悬空断裂，引擎内置全生命周期指针治理机制：
- **配置可扩展 + 技能自声明零硬编码发现**：一方面扫描 `butler.default.yaml` / `local.yaml` 中配置的 `external_pointer_scan_paths`（自动跳过 `.env` 密钥文件并过滤历史 Shell 权限白名单日志）；另一方面直接解析受管技能文档与脚本中引用的 `$HOME/.<tool>` / `~/.<tool>` 伴生隐藏目录及标准指针文件名，无需在源码中硬编码任何特定第三方套件名称。
- **伴生运行时树稳定留存（`sources/<suite-id>/repo`）**：当吸收或导入带有伴生工具（如 `tools/`、`mcp-servers/`）的多技能整仓时，除激活主变体入 `vault/suites/<suite-id>/` 外，自动在 `sources/<suite-id>/repo` 留存完整纯净运行时目录树，为外部指针提供永久稳定的规范寻址根路径。
- **事务级重写、独立校准与字节级回滚**：`organize` 在移动平铺目录的同时，按原文件格式（自动适配 Windows 反斜杠、JSON 双反斜杠转义、POSIX 正斜杠及外部目录联接）原子更新外部指针，并将原指针文件字节级备份入 `backups/<tx-id>/pointers/`；执行 `rollback` 时连同外部指针 100% 原样恢复；已组织化环境可随时通过 `reconcile-pointers` 独立巡检与修复外部指针。

### 同源集合与协同关联四维聚类

引擎自动构建四维关联图谱还原平铺技能间的内在联系：

- **同源公开仓库套件簇（`co_repo_suite_clusters`）**：所有溯源至同一公开 `repo_url` 且包含 $\ge 2$ 个不同技能的平铺项自动聚合，优先建议收敛为一个 `suites/<suite-id>` 成套技能集。
- **共享底层目录依赖簇（`shared_asset_dependency_clusters`）**：自动捕获共同引用 `../shared-references/` 等同级资源目录的平铺技能群，确保正向组织化与逆向扁平化时均不断裂。
- **跨技能互指协同家族（`related_skill_families`）**：解析技能正文间的编排调用与互斥边界互指图（无向连通分量），识别协同配套的同门技能组。
- **跨 Agent 重复拷贝（`cross_agent_duplicates`）**：识别散落在不同 Agent 目录下的同哈希冗余副本，组织化时自动去重归一。

### 扁平化与组织化双向转换流

```text
[传统扁平平铺形态 Flat Mode]
  ~/.agents/skills/<海量平铺目录 + 共享目录 + 克隆源>
  ~/.claude/skills/<重复拷贝>
  ~/.codex/skills/.system/ (只读原生保护)
        │                                       ▲
        │ 1. discover & generate-plan           │ A. flatten --scope <all|suite|category|skills>
        │ 2. organize --dry-run / --confirm     │    --mode <copy|symlink> [--unmount-butler]
        │    (原件存入 backups/<tx>/ 可随时回滚)  │    (自动物化套件 shared-references 等共享目录)
        ▼                                       │ B. rollback --tx latest (事务级字节原样还原)
[管家组织化形态 Organized Butler Mode]
  • Agent 目录仅剩: skill-butler + always_on/pinned + DIY (及只读 .system)
  • 控制面隔离库:   vault/suites/<suite-id>/ + vault/<L1>/<L2>[/<L3>]/ + sources/
```

---

## 分类体系、套件变体、长尾治理与配置脱敏

### 十大通用领域预设三级分类与 30+ 裂变机制

[butler/config/taxonomy.yaml](../butler/config/taxonomy.yaml) 预设覆盖通用软件工程与知识工作的十大一级领域（`engineering`、`infra-security`、`data-science`、`research`、`product-design`、`communication`、`business-ops`、`career-education`、`hardware-robotics`、`meta`）、三十余个二级子类及近百个三级子类：

- 支持将技能归入二级（`<L1>/<L2>`）或预设三级（`<L1>/<L2>/<L3>`），并支持通过 `ledger_ops.py add-category` 动态注册自定义三级或更深裂变层级。
- 独立技能分类节点直属达 `fission_threshold`（默认 `30`）时，`audit` 与 `commit` 自动触发分类裂变提醒并聚合高频标签簇，配合 `reclassify` 平滑下沉（已挂载软链自动跟随重连）；套件成员默认不参与裂变告警，`audit` 仅对偏离套件 `default_category` 的成员输出非阻断提示。进阶用户亦可自由组合结构化 `tags` 与 `conflict_group` 精细细分。
- Tier 1 `ledger/INDEX.md` 恒定汇聚到二级类目统计，三级及更深明细仅在 Tier 2 `ledger/views/<domain>.md` 与 `browse` 中按需披露。

### 成套技能集与主变体筛选器（Suite Variant Filter）

- 多技能仓库优先以 `vault/suites/<suite-id>/` 自成一类纳管，采用单一功能分类轴 `skills[].category`：套件默认按 `default_category` 整套统一归口（一个套件一类），成员在 `vault/` 内扁平存放并自动联接共享目录（如 `shared-references`）；上游原生目录仅作溯源与物理结构留存，不映射为嵌套分类。
- 支持 `reclassify-suite <suite_id> --category <路径>` 整包迁移套件归口（同步更新成员 `category` 且保持物理目录内聚不变）；若用户明确要求二次归类，亦可通过 `import-suite --category-map` 或单技能 `reclassify` 精细映射，默认不自动拆分套件分类。
- 针对同时打包了同级或嵌套多套宿主适配目录的仓库（如 `skills/` vs `skills-codex/` 或 `skills/skills-codex/`），集合重叠度算法自动分离平行变体容器，`import-suite --variant <主变体>` 强制仅激活唯一主变体进入 `catalog.json`，其余宿主变体归存至 `sources/<suite-id>/` 备查（支持按宿主绑定）。

### 双轨常驻、跨端 DIY 与同簇多路线必问推荐

- **双轨常驻 + 单宿主 DIY**：`always_on`（横切全流程守卫，必填理由，豁免冷门降级）与 `pinned`（阶段高频工具，建议 $\le 5$）默认在所有受管 Agent 间共享；各 Agent 可通过 `mount_mgr.py diy` 按需增删专属挂载或绑定套件变体。
- **同簇多路线一句话必问与推荐**：只要命中的 `conflict_group` 中存在 **$\ge 2$ 条非弃用活跃路线**，管家严禁静默独断或同载多个正文，必须先用一句话展示各路线的 `routing_hint` 并给出推荐项及推荐理由请用户选择。
- **受控元技能与原技能血缘**：元技能（`is_meta_skill: true`）新增与修改出口强制由管家 `staging/` 与快照补丁接管；`fork` 派生变体通过 `origin_skill_id` 持久化原技能血缘。

### 分层配置与隐私脱敏机制

- **公共基线配置**：[butler/config/butler.default.yaml](../butler/config/butler.default.yaml) 存放跨平台通用默认路径（`~/.skill-butler`、`~/.agents/skills` 等）与治理阈值，不含任何个人主机用户名或私有路径。
- **本地私有覆盖**：用户可将 [butler/config/local.example.yaml](../butler/config/local.example.yaml) 复制为 `butler/config/local.yaml`（或通过环境变量 `SKILL_BUTLER_CONFIG` 指定外部配置文件）存放本机自定义路径、个人常驻偏好与私有仓库映射；`local.yaml` 已由 `.gitignore` 强制排除，从架构层面杜绝个人隐私信息随源码外泄。

---

## 物理目录规范与确定性脚本接口

### 控制面目录拓扑

```text
~/.skill-butler/
├── ledger/                            # taxonomy.yaml / registry.json / modifications.yaml / agents.json / INDEX.md / views/
├── staging/                           # 新安装与上游更新待检疫隔离沙箱
├── vault/
│   ├── _shared/                       # 跨分类公共只读共享资产池
│   ├── suites/<suite-id>/             # 成套技能集专区（激活主变体 + 共享目录联接）
│   └── <L1>/<L2>[/<L3>...]/<id>/      # 规范多级归档目录
├── sources/<suite-id>/                # 留存规范伴生运行时树 (repo/) 与未激活的其他宿主变体目录备查
├── patches/<skill-id>/                # base.snapshot 干净上游快照 + local.patch 补丁
├── archive/<skill-id>/                # 软删除停用区（无损可恢复）
├── backups/tx-<timestamp>/            # 扁平 -> 组织化迁移事务原始备份包（含 entries/ 与 pointers/，支持一键字节级回滚）
└── butler/
    ├── SKILL.md                       # 自包含渐进路由与生命周期分发总入口
    ├── config/                        # taxonomy.yaml / butler.default.yaml / local.example.yaml
    ├── evals/trigger_cases.json       # 触发器正反例回归评测集
    ├── references/                    # sop-discover-convert / sop-install-classify / sop-modify-patch / sop-update-conflict
    └── scripts/                       # butler_cli.py / core.py / ledger_ops.py / mount_mgr.py / diff_engine.py / migrate_mgr.py
```

### 确定性脚本核心接口矩阵

| 脚本模块 | 核心子命令 | 关键职责与安全门禁 |
| :--- | :--- | :--- |
| `butler_cli.py` | `ledger` / `mount` / `diff` / `migrate` 及高频快捷命令 | 统一命令行路由总入口，透传 `--root` 与 `--json` |
| `migrate_mgr.py` | `discover` / `generate-plan` / `update-plan` / `organize` / `reconcile-pointers` / `flatten` / `rollback` | 存量扁平技能盘点、公开仓库 URL 溯源与远程候选防误绑校验、外部路径指针自发现与事务级同步更新/回滚、同源套件与关联家族聚类、扁平 $\leftrightarrow$ 组织化双向无损互转（强制 `--dry-run --confirm` 门禁） |
| `ledger_ops.py` | `init` / `add-category` / `reclassify` / `reclassify-suite` / `inspect-source` / `register-suite` / `import-suite` / `stage` / `commit` / `abort` / `rebuild` / `browse` / `search` / `record-use` / `check-drift` / `audit` / `archive` / `restore` / `purge` | 多级分类校验与 30+ 动态裂变、套件默认归口与批量重归类、Suite Variant Filter 过滤入库、同簇多路线必问标记、双轨冷热审计及 `purge --dry-run --confirm` 门禁 |
| `mount_mgr.py` | `register-agent` / `mount-butler` / `pin` / `unpin` / `diy` / `sync-mounts` / `mount-shared` / `status` | 全局共享常驻同步、单 Agent DIY 增减与套件变体绑定、Windows Symlink/Junction 自适应、宿主 `.system / builtin` 原生只读防遮蔽 |
| `diff_engine.py` | `snapshot` / `gen-patch` / `record-mod` / `stage-update` / `three-way` / `apply-update` | 原始基准幂等快照保护、手工漂移追认、未追认漂移更新阻断、非冲突草稿预合并（`--prepare-draft`）、四选一裁决及覆盖 `--dry-run --confirm` 门禁 |
