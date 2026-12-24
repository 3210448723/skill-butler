# Skill Butler

> 本地 Agent Skill 生态的**轻量级代理（Proxy）、管家（Butler）与控制面（Control Plane）**  
> 极致上下文节制 · 四层渐进式披露 · 规范三级分类与动态裂变 · 魔改留痕与三方冲突裁决 · 扁平与组织化双向无损互转

[![Version](https://img.shields.io/badge/version-v1.0.0-blue.svg)](./ROADMAP.md)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB.svg)](./requirements.txt)
[![License](https://img.shields.io/badge/license-MIT--NC-amber.svg)](./LICENSE)
[![Architecture](https://img.shields.io/badge/daemon-zero%20%28pure%20local%20CLI%29-success.svg)](./docs/skill_butler_design.md)

---

## 为什么需要 Skill Butler

随着本地积累的 Agent Skills（适用于 Claude Code、Codex、Cursor、Antigravity、OpenCode 等）增长至数十乃至上百个，传统的“平铺目录 + 全量静态注入”模式会迅速陷入困境：

- **上下文爆炸（Context Bloat）**：每次启动会话全量扫描上百个 `SKILL.md` 的 Frontmatter，不仅挤占宝贵上下文预算，更会因描述重叠导致严重的误触发与指令干扰。
- **分类失序与套件撕裂（Taxonomy Decay）**：缺乏规范多级目录，第三方单技能与自带目录结构的成套多技能仓库（甚至包含多套宿主变体的 Monorepo）混杂平铺，检索与维护成本极高。
- **存量黑盒与切换锁定（Legacy Lock-in）**：电脑中既有宿主自带的原生技能，也有从公开仓库拆散拷入的第三方技能与个人自研技能，缺乏自动溯源公开仓库链接与“扁平态 ⇄ 组织态”自由可逆转换能力。
- **本地魔改与上游更新互斥（Customization vs. Update）**：一旦为适配本地环境微调了第三方 Skill，上游更新极易静默冲掉定制心血。
- **多端资产割裂（Multi-Agent Fragmentation）**：不同 CLI Agent 各自维护独立目录，同一份技能多处重复拷贝、版本漂移。

**Skill Butler** 不引入任何后台守护进程或重型数据库，仅依托**物理隔离的本地文件系统 + 确定性 Python 脚本 + 轻量常驻触发头与自包含路由总控元技能**，为多端 Agent 构建统一的技能治理控制面。

---

## 核心特性

- **极简常驻扫描面与四层渐进式披露**：Agent 扫描区默认仅挂载 `skill-butler`（会话启动仅注入精炼的 Frontmatter 触发描述，激活后提供一步到位的自包含检索路由指引）及极少数常驻技能；其余技能按“常驻层 $\to$ 二级汇聚与套件骨架层（`INDEX.md`）$\to$ 三级+局部消歧层（`views/*.md` / `browse`）$\to$ 技能正文层”按需加载。
- **十大领域中英双语预设三级分类与 30+ 动态裂变**：内置正交、领域中立的中英双语三级分类树（[taxonomy.yaml](./butler/config/taxonomy.yaml)），确保中英文第三方公开技能均能获得高精度零样本归类建议；支持命令行 `add-category` 动态扩展子类；独立技能单节点直属达 `30+` 时自动输出标签聚类裂变建议，并支持 `reclassify` 无损下沉（自动重连挂载软链）；成套技能集成员默认豁免裂变告警。
- **成套技能集一等公民、单一分类轴与主变体筛选（Suite Variant Filter）**：多技能仓库优先以 `vault/suites/<suite-id>/` 整体纳管，采用单一功能分类轴 `skills[].category`：套件默认按 `default_category` 整套统一归口（一个套件一类），上游原生目录仅用于溯源与物理结构留存；支持通过 `reclassify-suite` 整包迁移类目，若用户明确要求二次归类亦可用 `--category-map` 或 `reclassify` 精细映射。自动推断核心流水线 `entrypoints` 并联接 `shared-references` 等共享目录；附带 `tools/`、`mcp-servers/` 等伴生脚本的整仓自动留存 `sources/<suite-id>/repo/` 规范运行时树；集合重叠检测算法自动识别同级或嵌套平行宿主变体，仅激活一套主变体进入检索索引，其余变体归存 `sources/` 备查。
- **外部路径指针与外围配置闭环治理**：自动扫描宿主外围配置（如 `mcp.json`、`config.toml`）并零硬编码自发现技能声明的伴生隐藏目录（如 `~/.<tool>/repo`、`repo.txt` 及外部软链），在 `organize` 与 `reconcile-pointers` 时事务级同步更新旧路径指针，`rollback` 时字节级原样还原，彻底杜绝迁移后伴生脚本寻址断裂。
- **双轨常驻 + 跨端共享与单宿主 DIY**：严格区分贯穿全流程的横切守卫技能（`always_on`，豁免冷门降级审计）与阶段高频工具（`pinned`）；默认多 Agent 共享全局常驻集，同时各 Agent 可通过 `diy` 独立增删挂载或绑定专属套件变体。
- **宿主内置原生技能只读防遮蔽**：自动识别宿主 `.system/`、`builtin/skills/` 等原生调优技能，永久只读保留并严厉拦截同名外部软链遮蔽。
- **相似技能簇一句话必问与推荐**：当同名或相似技能簇存在多条活跃路线时，强制先用一句话展示各自的适用边界（`routing_hint`）并给出推荐理由请用户选择，严禁静默瞎猜或将多份正文同时塞入上下文。
- **魔改幂等快照与三方冲突四选一裁决**：修改外部技能前自动锁定干净 `base.snapshot`，生成 Unified Diff `local.patch` 与语义留痕；绕过管家的手工改动由哈希漂移检测兜底硬阻断静默覆盖，更新冲突提供 **AI 辅助三方合并 / 接受上游覆盖 / 保留本地 / 转为独立 Fork（保留原技能血缘）** 四选一裁决。
- **存量扁平技能溯源聚类与双向无损互转**：一键只读扫描本机存量平铺技能，自动区分宿主原生、第三方（多层证据链还原公开或企业自建 Git 仓库链接）与本地自研，自动聚合原本同属一个公开仓库或存在互指协同关系的技能家族，支持带事务备份的 `organize`（扁平 $\to$ 组织化）、`flatten`（组织化 $\to$ 扁平）与 `rollback`（字节级原样回滚）。
- **严格遵循开闭原则（OCP）的可扩展架构**：新增 Agent 客户端、扩展自建 GitLab/Gitea 托管域名、调整分类裂变/置顶预算阈值仅需配置 YAML；CLI 总入口支持通过 `plugins/` 目录或 `ext_*.py` 动态挂载扩展命令域，无需改动核心源码。

---

## 系统架构与四层渐进披露

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    Agent 接入层 (Adapter Layer)                          │
│  ~/.agents/skills/   ~/.claude/skills/   ~/.codex/skills/ (只读保 .system)│
│  └── [Symlink / NTFS Junction] -> skill-butler + always_on/pinned + DIY │
└───────────────────────────────────┬─────────────────────────────────────┘
                                    │
        Tier 0 常驻触发头 + 自包含路由入口 ──► Tier 1 全局骨架 (ledger/INDEX.md)
                                              │
        Tier 3 按路径读单一 SKILL.md  ◄── Tier 2 局部消歧 (browse / search / views/)
                                    │
┌───────────────────────────────────▼─────────────────────────────────────┐
│                 隔离控制面与数据面 (Control & Data Plane)                 │
│  ledger/ (权威台账、三级分类树、留痕账本) | staging/ (暂存检疫沙箱)         │
│  vault/suites/<suite-id>/ (成套技能集)   | vault/<L1>/<L2>/<L3>/ (规范库) │
│  sources/ (备查平行变体) | patches/ (快照补丁) | archive/ | backups/       │
└─────────────────────────────────────────────────────────────────────────┘
```

跨平台兼容性：在 Windows 未开启开发者模式且非管理员提权终端下，挂载引擎会自动从符号链接无缝回退至免特权的 **NTFS 目录联接（Junction）**；目录树 SHA-256 计算自动归一化文本换行符，彻底消除 `CRLF/LF` 引发的伪漂移告警。

---

## 快速开始

### 环境要求与依赖安装

需要 Python `3.10+`，核心运行仅依赖 `PyYAML`（支持免安装直接调用脚本，亦推荐以可编辑包安装获得全局 `skill-butler` 命令）：

```bash
pip install -r requirements.txt
# 可选：注册全局 skill-butler 命令行入口
pip install -e .

# 一键环境与跨平台软链/Junction 能力诊断
python butler/scripts/butler_cli.py doctor
```

### 个性化配置与隐私脱敏

仓库内置已脱敏的公共默认配置 [butler/config/butler.default.yaml](./butler/config/butler.default.yaml)。如需自定义本机控制面路径、各 Agent 扫描目录、个人默认 `always_on / pinned` 清单或私有仓库链接映射，请复制模板创建本地配置文件（已在 `.gitignore` 中严格排除，绝不会被提交至 Git）：

```bash
cp butler/config/local.example.yaml butler/config/local.yaml
```

### 初始化控制面与接入新技能

```bash
# 初始化 ~/.skill-butler 控制面并部署管家引擎
python butler/scripts/butler_cli.py init
python butler/scripts/butler_cli.py mount mount-butler

# 探测外部目录（自动识别单技能 vs 多技能套件及平行宿主变体）
python butler/scripts/butler_cli.py inspect /path/to/candidate-repo

# 单技能暂存检疫与规范三级分类入库
python butler/scripts/butler_cli.py ledger stage /path/to/my-skill --source-ref "owner/repo"
python butler/scripts/butler_cli.py ledger commit my-skill \
  --category "data-science/ml-lifecycle/inference-serving" \
  --tags "vllm,gpu,serving"

# 多宿主变体套件过滤导入（仅激活主变体入索引，其余变体存 sources/ 备查）
python butler/scripts/butler_cli.py import-suite /path/to/multi-skill-repo \
  --suite "research-pack" \
  --description "端到端科研工作流套件" \
  --variant "skills" \
  --default-category "research/manuscript/paper-drafting"
```

### 存量扁平技能盘点与“扁平 ⇄ 组织化”双向转换

如果您电脑上已经平铺安装了大量历史 Skill，可先执行零写入的只读溯源与聚类分析，再安全切换：

```bash
# 只读盘点本机存量技能：区分宿主原生/第三方/自研，推断公开仓库链接与同源关联簇
python butler/scripts/butler_cli.py discover --out migration_inventory.json

# 生成可人工审阅与微调的转换蓝图
python butler/scripts/butler_cli.py generate-plan --out migration_plan.json

# 正向转换（扁平 -> 组织化）：先预览受影响路径与外部路径指针同步清单，确认无误后执行（原件自动存入 backups/ 事务包）
python butler/scripts/butler_cli.py organize --plan migration_plan.json --dry-run
python butler/scripts/butler_cli.py organize --plan migration_plan.json --confirm

# 已组织化环境随时独立巡检并修复外部伴生路径指针（如 ~/.<tool>/repo、mcp.json 等）
python butler/scripts/butler_cli.py reconcile-pointers --dry-run
python butler/scripts/butler_cli.py reconcile-pointers --confirm

# 逆向转换方式一：事务级一键原样回滚至迁移前现场（连同外部路径指针文件字节级还原）
python butler/scripts/butler_cli.py rollback --tx latest --dry-run
python butler/scripts/butler_cli.py rollback --tx latest --confirm

# 逆向转换方式二：将全部或指定范围的组织化技能重新导出铺平为独立物理目录（自动补齐共享依赖目录）
python butler/scripts/butler_cli.py flatten --scope all --mode copy --unmount-butler --dry-run
python butler/scripts/butler_cli.py flatten --scope all --mode copy --unmount-butler --confirm
```

### 本地魔改留痕与上游更新三方裁决

```bash
# 修改第三方技能前锁定原始上游快照，修改后生成补丁并登记语义原因
python butler/scripts/butler_cli.py snapshot vllm-deploy
# ... 编辑 ~/.skill-butler/vault/.../vllm-deploy 内文件 ...
python butler/scripts/butler_cli.py record-mod vllm-deploy --reason "适配内网镜像源并默认开启显存长度限制"

# 上游新版到达时执行更新预检与三方合并草稿准备
python butler/scripts/butler_cli.py stage-update vllm-deploy /path/to/vllm-deploy-v2
python butler/scripts/butler_cli.py three-way vllm-deploy --prepare-draft /tmp/vllm-merged

# 预览并确认应用裁决（支持 fast_forward / merged / accept_upstream / keep_local / fork）
python butler/scripts/butler_cli.py apply-update vllm-deploy --strategy merged --merged-dir /tmp/vllm-merged --dry-run
python butler/scripts/butler_cli.py apply-update vllm-deploy --strategy merged --merged-dir /tmp/vllm-merged --confirm
```

---

## 仓库目录结构

```text
.
├── butler/                            # 管家元技能本体与确定性控制面引擎
│   ├── SKILL.md                       # 自包含渐进路由与生命周期分发总入口
│   ├── config/
│   │   ├── taxonomy.yaml              # 十大通用领域预设三级分类基线 (支持动态裂变扩展)
│   │   ├── butler.default.yaml        # 公共默认运行参数 (已脱敏)
│   │   └── local.example.yaml         # 个人本地覆盖配置模板 (复制为 local.yaml 使用)
│   ├── evals/
│   │   └── trigger_cases.json         # 触发器正反例边界回归评测集
│   ├── references/                    # 按需披露的生命周期标准作业手册 (SOPs)
│   │   ├── sop-discover-convert.md    # 存量扁平盘点溯源与双向互转规程
│   │   ├── sop-install-classify.md    # 发现、安装归类与套件主变体筛选规程
│   │   ├── sop-modify-patch.md        # 受控魔改快照留痕与手工漂移追认规程
│   │   └── sop-update-conflict.md     # 上游更新与三方冲突四选一裁决规程
│   └── scripts/                       # 纯确定性本地执行脚本 (禁止 LLM 手拼台账)
│       ├── butler_cli.py              # 统一 CLI 总入口
│       ├── core.py                    # 配置加载、原子写盘、归一化哈希、分类树与跨平台链接底座
│       ├── ledger_ops.py              # 台账治理、动态建类/裂变、套件变体导入、渐进检索与审计
│       ├── mount_mgr.py               # 多宿主共享常驻挂载、单宿主 DIY 与内置原生只读防遮蔽
│       ├── diff_engine.py             # 基准快照、Unified Diff、漂移阻断与三方冲突裁决
│       └── migrate_mgr.py             # 存量扁平技能溯源聚类与扁平 <-> 组织化双向转换引擎
├── docs/
│   └── skill_butler_design.md         # 完整架构设计规范文档 (RFC-001)
├── tests/
│   ├── sandbox_phase1_verify.py       # 核心底座与最小闭环沙箱测试
│   └── test_full_regression.py        # 七大核心测试组全量自动化回归套件
├── PROJECT_STATE.md                   # 项目状态与关键架构决策记录
├── ROADMAP.md                         # 开发进展与版本演进路线图
├── requirements.txt                   # 运行与测试依赖清单
└── LICENSE                            # MIT Non-Commercial (MIT-NC) 许可协议
```

---

## 运行自动化测试

所有测试均在操作系统临时沙箱目录内闭环执行，不会触碰或修改本机任何真实 Agent 目录：

```bash
python tests/sandbox_phase1_verify.py
python tests/test_full_regression.py
```

---

## 文档导航与演进路线

- 详细架构规范与数据契约：[docs/skill_butler_design.md](./docs/skill_butler_design.md)
- 当前开发进展与未来规划：[ROADMAP.md](./ROADMAP.md)
- 跨会话工程状态与决策摘要：[PROJECT_STATE.md](./PROJECT_STATE.md)

---

## 开源许可协议

本项目采用 **MIT Non-Commercial License（MIT-NC，MIT 非商业开源许可协议）** 发布，详见 [LICENSE](./LICENSE)。欢迎个人开发者、学术科研团队与非营利开源社区自由使用、修改与分享；任何商业化使用、付费托管服务（SaaS）或嵌入商业闭源产品须事先获得著作权人书面商业授权。
