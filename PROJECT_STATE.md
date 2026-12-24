# Skill Butler（Meta-Skill）跨会话项目状态看板

## 当前版本与开源发布状态

- **当前版本**：`v1.0.0`（已完成核心底座、全生命周期编排、冲突裁决引擎、存量扁平双向转换器、分层脱敏配置、开源文档体系与 MIT-NC 协议配置，通过全量自动化回归测试，具备直接推送至 GitHub 公开发布条件）。
- **隐私脱敏状态**：**已通过全仓扫描核验**——源码、测试与全部受版本控制文档均已剔除本机驱动器路径、系统用户名及个人私有资产标识；本机个性化配置已下沉至由 [.gitignore](./.gitignore) 严格排除的 `butler/config/local.yaml`。

## 已交付核心模块与文档索引

- **项目门户、路线图与许可协议**
  - [README.md](./README.md)：项目定位、架构图、快速上手、双向互转教程与目录导航
  - [ROADMAP.md](./ROADMAP.md)：`v1.0` 已完成能力矩阵与 `v1.1` ~ `v2.0` 演进路线图
  - [docs/skill_butler_design.md](./docs/skill_butler_design.md)：完整架构设计规范（v2.5）
  - [LICENSE](./LICENSE)：MIT Non-Commercial License（MIT-NC）非商业开源许可协议
  - [.gitignore](./.gitignore) 与 [requirements.txt](./requirements.txt)
- **管家元技能入口、配置层、SOP 手册与评测集**
  - [butler/SKILL.md](./butler/SKILL.md)：自包含渐进路由与全生命周期 SOP 分发总入口
  - [butler/config/taxonomy.yaml](./butler/config/taxonomy.yaml)：十大通用领域预设三级分类基线（内置 `fission_threshold: 30`）
  - [butler/config/butler.default.yaml](./butler/config/butler.default.yaml) 与 [butler/config/local.example.yaml](./butler/config/local.example.yaml)：脱敏公共配置与本地覆盖模板
  - [butler/references/sop-discover-convert.md](./butler/references/sop-discover-convert.md)
  - [butler/references/sop-install-classify.md](./butler/references/sop-install-classify.md)
  - [butler/references/sop-modify-patch.md](./butler/references/sop-modify-patch.md)
  - [butler/references/sop-update-conflict.md](./butler/references/sop-update-conflict.md)
  - [butler/evals/trigger_cases.json](./butler/evals/trigger_cases.json)：8 正例 + 5 反例触发器边界回归评测集
- **确定性 CLI 引擎与自动化回归测试**
  - [butler/scripts/butler_cli.py](./butler/scripts/butler_cli.py)
  - [butler/scripts/core.py](./butler/scripts/core.py)
  - [butler/scripts/ledger_ops.py](./butler/scripts/ledger_ops.py)
  - [butler/scripts/mount_mgr.py](./butler/scripts/mount_mgr.py)
  - [butler/scripts/diff_engine.py](./butler/scripts/diff_engine.py)
  - [butler/scripts/migrate_mgr.py](./butler/scripts/migrate_mgr.py)
  - [tests/sandbox_phase1_verify.py](./tests/sandbox_phase1_verify.py)
  - [tests/test_full_regression.py](./tests/test_full_regression.py)

## 关键架构决策基线

- **四层渐进式披露与多级分类裂变**：会话启动仅暴露 `skill-butler` 与极少数常驻技能的 Frontmatter，激活后由自包含 `SKILL.md` 提供零试错检索指令并将复杂治理按需分流至 `references/sop-*.md`；Tier 1 `INDEX.md` 按二级汇聚保持结构化低体积；预设十大领域中英双语三级分类，支持 CLI `add-category` 动态建类与独立技能 `30+` 规模裂变提醒（套件成员默认豁免）。
- **双轨常驻、跨端共享与单宿主 DIY**：区分 `always_on`（横切守卫，豁免冷门降级）与 `pinned`（阶段高频）；默认多宿主共享全局常驻集，支持 `mount_mgr.py diy` 单宿主个性化覆盖。
- **宿主原生只读保护与套件主变体筛选**：永久只读保护宿主 `.system`、`builtin/skills` 等原生技能并拦截同名软链遮蔽；基于集合重叠算法分离同级及嵌套平行宿主变体，仅激活主变体入检索索引，其余存 `sources/` 备查；采用单一功能分类轴，套件默认按 `default_category` 一套件一类并支持 `reclassify-suite` 整包归口（显式二次归类仍受支持）。
- **存量扁平溯源聚类、外部指针闭环治理与双向无损互转**：多层证据链自动还原第三方平铺技能的公开仓库 URL（含远程候选描述一致性防误绑校验），聚合同源拆散集合与互指协同家族；自动发现并事务级更新外部伴生路径指针文件（如 `~/.<tool>/repo`、`repo.txt`、`mcp.json`）及留存 `sources/<suite>/repo` 伴生运行时树，提供 `organize`、`reconcile-pointers`、`flatten` 与字节级 `rollback`。
- **魔改零静默覆盖与同簇必问推荐**：同簇多活跃路线强制一句话展示 `routing_hint` 并附推荐理由；外部魔改幂等快照留痕，手工漂移硬阻断更新，提供四选一三方冲突裁决并固化 `fork` 原技能血缘。

## 自动化验证记录

- `python tests/sandbox_phase1_verify.py`：100% 通过。
- `python tests/test_full_regression.py`：测试组 A ~ G 全量 100% 通过。
- 全仓脱敏审计与 Markdown 标题零序号纪律扫描：100% 通过。
