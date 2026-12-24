# 开发进展与演进路线图

本文档记录 **Skill Butler（Meta-Skill）** 的当前已交付里程碑、各核心子系统成熟度，以及后续版本的演进规划。

---

## 当前开发进展总览（v1.0 已完成全量回归验收）

当前 `v1.0` 核心控制面已完成架构设计、全模块确定性脚本实现、生命周期按需 SOP 编写、配置脱敏隔离及六大核心测试组沙箱自动化回归验证，达到可正式投产与开源发布状态。

| 核心子系统 | 当前状态 | 已落地能力摘要 |
| :--- | :--- | :--- |
| **物理隔离与跨端挂载引擎** | 已完成并验证 | 独立 `~/.skill-butler` 控制面；支持 Claude Code、Codex、Cursor、Antigravity 与通用 `.agents`；Windows 自动兼容 Symlink 与免特权 NTFS Junction |
| **规范三级分类与动态裂变** | 已完成并验证 | 预设十大通用领域中英双语三级分类树（`taxonomy.yaml`）；支持 CLI `add-category` 动态扩展三级/四级子类、`reclassify` 自动重连软链、独立技能 `30+` 规模自动触发标签聚类裂变提醒（套件成员默认豁免） |
| **四层渐进式披露与同簇消歧** | 已完成并验证 | 会话启动仅注入精炼 Frontmatter，激活后由自包含 `SKILL.md` 一步直达检索路由并将低频流程分流至按需 SOP；Tier 1 `INDEX.md` 二级汇聚防膨胀；Tier 2 局部视图（套件视图按统一 `category` 分组）与同簇多活跃路线一句话 `routing_hint` 对比推荐机制 |
| **套件纳管、单一分类轴与主变体筛选** | 已完成并验证 | 一等公民 `suites` 模型，单一功能分类轴 `skills[].category` + 套件 `default_category` 默认一套件一类，支持 `reclassify-suite` 整包归口（同时尊重用户显式二次归类）；自动推断流水线 `entrypoints` 并联接 `shared-references` 等共享目录；整仓伴生运行时（`tools/`、`mcp-servers/`）自动留存 `sources/<suite>/repo`；集合重叠算法自动分离同级及嵌套平行宿主变体 |
| **外部路径指针与伴生配置闭环治理** | 已完成并验证 | 配置可扩展扫描 + 技能自声明 `~/.<tool>` 零硬编码发现；`organize` 与独立 `reconcile-pointers` 自动备份并重写外部路径指针文件及软链，`rollback` 字节级原样回滚 |
| **双轨常驻、单宿主 DIY 与原生保护** | 已完成并验证 | 区分 `always_on`（横切守卫，豁免冷门降级）与 `pinned`（阶段高频）；默认多端共享 + 单宿主 `diy` 增删与变体绑定；宿主 `.system / builtin` 原生技能永久只读防遮蔽 |
| **魔改留痕与三方冲突裁决引擎** | 已完成并验证 | 幂等原始基准 `base.snapshot`、Unified Diff `local.patch`、`modifications.yaml` 语义留痕；手工修改哈希漂移硬阻断更新；支持预合并草稿与四选一冲突裁决（含 `fork` 原技能血缘固化） |
| **存量扁平溯源聚类与双向互转** | 已完成并验证 | 只读识别宿主原生/第三方/本地自研技能，多层证据链提取公开仓库 URL（含远程同名异义防误绑校验），自动聚合同源拆散套件与互指协同家族；支持确定性 `update-plan`、事务级 `organize`、`flatten` 与字节级 `rollback` |
| **高危门禁、触发评测与配置脱敏** | 已完成并验证 | 销毁、覆盖与批量转换全量强制 `--dry-run` 与 `--confirm` 二次确认；内置正反例 `trigger_cases.json`；公共默认配置与本地私有 `local.yaml` 物理分离脱敏 |

---

## 近期演进规划（v1.1 生态直连与防遗忘增强）

聚焦上游远程源一键拉取检疫、静默巡检通知与超长会话防遗忘能力：

- **远程源直通检疫沙箱（Remote Fetch Interceptor）**
  - 新增 `butler_cli.py fetch <github-url | owner/repo[@subpath]>`，支持通过 Git Sparse-Checkout 或轻量归档流直接将远程单个子目录或整套仓库拉入 `staging/` 并自动串联 `inspect-source`，无需手动前置克隆。
  - 提供对主流社区技能命令行（如 `npx skills`）的沙箱环境变量/目录包装器，从源头拦截外部安装器向全局 Agent 目录的平铺写入。
- **跨宿主会话启动防遗忘钩子模板（SessionStart & PreCompact Hooks）**
  - 提供一键可选安装的轻量级 `SessionStart` 与上下文压缩后恢复提示（Hook 模板），确保在超长多轮编码会话经历上下文自动压缩后，Agent 依然保持对 `skill-butler` 四层渐进路由的感知。
- **定时静默更新巡检摘要（Silent Upstream Digest）**
  - 新增纯只读巡检子命令 `check-updates`，批量比对所有 `external_git` 技能与套件的远程最新 Commit / Tree Hash，生成零打扰的待更新与潜在冲突周报，绝不后台自动改写 `vault/`。

---

## 中期演进规划（v1.2 混合语义检索与自动化评测基座）

面向数百至上千个技能的超大规模知识工程库提供更高精度的检索与评测工具：

- **可选可插拔的本地混合检索引擎（BM25 + 轻量向量索引）**
  - 在保持零强制重依赖的前提下，为 `500+` 规模技能库提供可选的本地 BM25 与轻量级语义嵌入重排插件，进一步提升跨语种与模糊意图下的 Top-K 候选召回率。
- **多模型在线触发器基准评测器（Live Trigger Eval Harness）**
  - 新增 `eval_runner.py`，支持对接主流兼容接口在真实大模型上批量回放 `butler/evals/trigger_cases.json` 及各子技能触发集，自动输出精确率（Precision）、召回率（Recall）与误触发混淆矩阵。
- **交互式终端看板（Optional TUI Explorer）**
  - 提供基于终端的轻量交互界面，支持可视化浏览三级分类树、审阅三方合并 Diff 冲突块及一键切换单宿主 DIY 挂载矩阵。

---

## 远期演进规划（v2.0 声明式团队同步与沙箱静态安全审计）

从个人多端控制面拓展至团队级规范共享与准入安全治理：

- **声明式环境锁文件与跨设备同步（Declarative `butler-lock.yaml`）**
  - 支持将台账中的公开仓库引用、套件主变体选择、规范分类映射及本地补丁导出为不含个人隐私路径的声明式清单，在新开发机或团队成员间一键复现一致的技能控制面，同时叠加上层各自的 `local.yaml` 个性化配置。
- **暂存区静态安全准入扫描（Staging Security Vetting）**
  - 在外部第三方技能处于 `staging/` 检疫阶段时，自动扫描其附带脚本中的高风险行为模式（如异常外联请求、敏感凭据目录读取、无确认破坏性指令），在 `commit` 前输出风险评级报告。
