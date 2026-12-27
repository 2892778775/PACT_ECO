# PACT-ECO Kimi Work 开发执行 SPEC

**英文名称：** PACT-ECO — Parallel Adaptive Closure for One-Iteration Timing ECO  
**中文名称：** 并行自适应单次迭代时序 ECO 收敛  
**版本：** v2.2（双环境开发版，替代 v2.1；新增本地 ISF 仿真接口与公司侧集成路线）  
**本地交付物：** 可运行、可测试、可复现、无公司敏感数据的 Python Mock 闭环代码库  
**本地开发环境：** 家庭环境 + Kimi；零真实 EDA license、零公司 PDK/DB/源码  
**公司集成环境：** 公司批准环境 + OpenCode + Kimi3.1 + 内部 ISF + 内部 ECO flow  
**真实工具目标：** ISF 编排的 PrimeTime DMSA + Implementation + RC Extraction + Signoff STA/IREM  
**默认开发原则：** 无真实 PDK、无商业 EDA、无 LLM 也必须完成 Mock MVP；不得猜测或硬编码内部 ISF API

---

## 0. Kimi Work 使用规则

### 0.1 默认执行方式

1. 按 **M0 → M7** 顺序开发；每个里程碑单独形成可运行版本。
2. 未完成当前里程碑的 DoD（Definition of Done），不得进入下一里程碑。
3. 每次修改后运行相关测试；里程碑结束时运行全量测试。
4. 优先实现本 SPEC 的接口和测试，不自行增加深度学习、LLM、复杂优化器或真实工具依赖。
5. 真实商业工具未提供前，只实现 adapter 接口、能力模型和明确的 `NotImplementedError`；不得伪造真实 PT-DMSA 运行结果。
6. 所有 Mock 输出必须带 `synthetic: true`，不得作为真实芯片 QoR 结论。
7. 所有最终 clean 接受必须经过 Signoff Adapter 和 Independent Verifier；Planner、ResidualModel 或 Agent 均无权直接接受。
8. 若需求冲突，优先级为：**签核可信 > 状态隔离与回滚 > 数据与基线安全 > 测试确定性 > 工程师可操作性 > 资源可控性 > 功能数量 > 模型复杂度**。
9. 任何异常终止、用户取消、资源耗尽或进程崩溃，都必须进入可诊断终态，并执行 license、子进程和临时资源回收；不得留下孤儿 job 或锁。
10. 任何模型、策略、动作模板和人工校正的升级，都必须版本化、限定生效范围、可审计、可回退；不得静默改变进行中的 trial。
11. 平台启动前必须给出资源估算和边界检查；用户未明确提高预算时，不得突破 disk、license、机器、CPU、内存、wall-time、trial 或 rescue 上限。
12. 用户交互默认提供“结论—证据—影响—建议动作—恢复命令”，不得要求工程师从海量原始日志中自行定位问题。
13. 本地开发只能使用 synthetic/public 且明确允许外出的数据；不得上传公司 netlist、DEF、SDC、SPEF、PDK、内部 flow、ISF 文档、license、路径或凭据。
14. Core、Planner、Verifier、ResidualModel 不得 import ISF SDK 或依赖公司绝对路径；所有 ISF 差异必须封装在 `FlowOrchestratorAdapter` 和公司侧 mapping pack 中。
15. 本地必须实现 `MockISFAdapter` 与编排契约测试；公司侧真实 ISF 接入必须复用同一组契约测试，禁止另建一套业务语义。

### 0.2 每个里程碑的开发输出

每个里程碑必须交付：

```text
可运行代码
+ 对应配置/fixture
+ 单元或集成测试
+ 可复现 CLI 命令
+ 结构化运行结果
```

禁止只写伪代码、架构图或文档而不实现当前里程碑功能。

### 0.3 首轮开发范围

Kimi Work 首次接到本 SPEC 时，默认只执行 **M0 和 M1**，运行测试并汇报结果。后续里程碑按用户指令继续，避免一次性生成大量未验证代码。

---

## 1. 产品契约

### 1.1 目标

在一次外部 ECO iteration 内，通过多个受控 ECO trial，提高 post-route timing violations clean 的概率。每个 trial 可具有不同 timing target、QoR side-effect tolerance、DMSA effort 和物理扰动预算；trial 内部允许多轮候选搜索和组合验证。

系统利用计算空间换取外部迭代时间，但必须记录完整 trial、CPU/Checkpoint 成本，不能以隐藏计算量夸大收益。

### 1.2 One iteration

一次 iteration 从同一个 pre-ECO baseline checkpoint 出发，允许：

```text
历史 warm start
→ Repairability gate
→ 多个 repair plan/trial
→ 并行或分批 implementation
→ Checkpoint 观察
→ Continue / Rescue / Stop
→ 存活 trial 完成 extraction + signoff
→ 选择 clean incumbent 或全部回滚
```

只有被 Verifier 接受的 incumbent 可以更新主数据库。

### 1.3 Trial 与内部迭代

一个 trial 包含独立配置、checkpoint、DMSA 搜索、change set、implementation、可选 rescue、最终 signoff 和 verdict。

以下均计为已消耗 trial：

- Verifier reject；
- Early stop；
- Implementation failure；
- Change-set fidelity failure；
- Rescue 后仍未通过。

Early-stopped 且没有最终 signoff 的 trial 必须标记 `censored=true`，不得标记为真实 signoff failure。

### 1.4 Clean 合同

Clean 必须满足版本化 `QoRContract`：

- 所有指定 scenario 的 setup/hold 达标；
- 指定 max transition/max capacitance/max fanout 达标；
- 不产生不允许的新物理 DRC／SI／physical 问题；
- Area/power/buffer/displacement 不超过全局硬约束；
- Change-set fidelity 达标；
- 最终 signoff 完整且口径一致；
- Independent Verifier 返回 `ACCEPT`。

### 1.5 Timing 指标

常规 TNS 只累加负 slack，不使用“TNS=+5 ps”表示正裕量。

```text
WNS@m = min(slack_i - m)
TNS@m = sum(min(slack_i - m, 0))
NVP@m = count(slack_i < m)
```

`TNS@5ps=0` 表示统计范围内所有 endpoint 至少有 5 ps slack。

### 1.6 MVP 范围

```text
阶段：Post-route ECO
检查：Setup、hold、max transition、max capacitance、max fanout
动作：VT swap、sizing、delay/buffer insertion
规划：默认 baseline + 预定义互补模板 + 动态补充
模型：规则、历史残差、加权分位数、当前 design bias 校准
早停：确定性失败 + shadow 概率建议 + 可配置高置信度停止
救援：同一 trial 内一次低扰动 rescue flow
验收：Mock 或真实 signoff + 独立 Verifier
```

MVP 不包括 RTL 修改、SDC 自动修改、大规模 CTS、复杂 clock ECO、深度强化学习、真实 signoff 替代模型。

### 1.7 平台责任边界

平台只负责：诊断、候选生成、组合评价、受控调度、实现观察、风险建议、有限 rescue、真实 signoff 调用和独立验收。

未经用户显式授权，平台不得：

- 修改 SDC、timing exception、clock definition 或 signoff 验收口径；
- 跳过激活 scenario、降低最终 signoff 精度或用模型结果替代 signoff；
- 执行 RTL、CTS、宏观 floorplan 或大规模物理重构；
- 超出允许动作白名单使用 clock ECO、buffer removal 或复杂 SI ECO；
- 自动增加 trial、rescue、worker、license 队列或机器；
- 将设计数据上传到外部服务，或读取与当前 run 无关的项目数据；
- 静默升级模型、策略、action template 或全局人工 override；
- 在资源耗尽后通过删除 baseline、incumbent、审计日志或必需 checkpoint 来继续运行。

### 1.8 用户控制面

用户必须能够分别控制：

| 控制面 | 用户可设置内容 |
|---|---|
| Analysis | Scenario 集、检查类型、L1/L2 fidelity、PBA/SI/variation 口径 |
| Repair | 允许动作、区域/cell 排除、最大 buffer、sizing、displacement、rescue 次数 |
| Decision | `off/shadow/enforce` 早停、是否允许动态 trial、是否允许人工审批后继续 |
| Resource | Disk、CPU、RAM、机器、wall-time、DMSA/implementation/signoff license 与 job 上限 |
| Data | 历史项目可见范围、脱敏级别、保留周期、support bundle 内容、是否允许联网 |
| Upgrade | 模型/策略/template 版本、canary 范围、生效 trial 边界、回退版本 |
| Acceptance | 全局硬约束、局部软目标、incumbent 优先级；修改验收口径必须形成新合同版本 |

### 1.9 资源档位

| 档位 | Trial/并行 | Implementation/Signoff | Rescue | 用途 |
|---|---|---|---|---|
| `mock` | 用户设置，默认小预算 | 0 真实 license | Mock 可开 | 开发、测试、回放 |
| `plan_only` | 默认串行 | 0 implementation、0 signoff | 关闭 | 只看诊断和 repair plan |
| `minimal` | 1 trial、1 slot | 各最多 1 个受控 job | 默认关闭 | 资源紧张、快速验证 |
| `balanced` | 默认少量 trial、有限并行 | 独立设置各类 license 上限 | 最多 1 次 | 默认真实运行 |
| `closure_max` | 允许较大 portfolio | 仍受全部硬上限约束 | 用户设置 | 用资源换 Closure@1 |
| `custom` | 全部显式设置 | 全部显式设置 | 显式设置 | 高级用户 |

真实运行时，`max_run_disk_gb`、`max_total_cpu_hours`、`max_wall_minutes`、各类 license/job 上限不得为 `null` 或 `unlimited`。若用户选择 `closure_max`，仍必须给出有限值。

### 1.10 资源耗尽行为

用户可选择：

```text
STOP_NEW_AND_FINISH_CURRENT（默认）
STOP_ALL_AND_KEEP_INCUMBENT
PAUSE_FOR_USER
PLAN_ONLY_FALLBACK（仅在尚未占用 implementation 资源时）
```

平台不得通过自动放宽 QoRContract、跳过 signoff、删除安全 checkpoint 或无限排队来规避资源边界。

### 1.11 双环境开发与数据边界

| 项目 | 家庭本地环境 | 公司集成环境 |
|---|---|---|
| 主要开发者 | Kimi | OpenCode + Kimi3.1 |
| 数据 | 仅 synthetic/public、可外发数据 | 公司批准的真实 DB、PDK、flow 和历史记录 |
| EDA | Mock DMSA/Implementation/Signoff | 内部 ISF 调用真实 EDA tools |
| 编排 | Local Orchestrator + MockISFAdapter | ISFOrchestratorAdapter |
| 资源 | 本地 CPU/RAM/disk，0 真实 license | ISF 队列、机器、license、内部存储 |
| 目标 | M0—M7 本地 MVP 与契约测试 | C0—C6 分阶段真实集成 |
| 网络/升级 | 默认禁止外网和公司数据上传 | 按公司安全策略执行 |
| 交付 | 可移植代码、测试、schema、handoff manifest | ISF mapping、真实 adapter、集成报告 |

本地仓库不得包含：公司凭据、内部 URL、真实 license feature、内部工具命令模板、真实设计路径、公司 log 或任何可反向识别设计的信息。公司集成时通过私有 mapping pack 和 secret reference 注入，不写入公共配置。

---

## 2. PrimeTime DMSA 能力复用与扩展边界

### 2.1 真实流程必须直接复用的能力

| PT-DMSA 能力 | PACT-ECO 用途 | 禁止事项 |
|---|---|---|
| 多场景分析 | 统一评价所有 mode/corner | 不以单场景结果代替 MMMC |
| ECO timing graph/composite graph | 根因定位与跨场景评价 | 不在外部重复实现 signoff STA |
| Calibrated estimation | L1 快速候选筛选 | 不作为最终 clean 证据 |
| Setup/hold fixing | 生成 VT/sizing/buffer/delay 候选 | 不假设收益可独立相加 |
| Timing DRV fixing | 生成 transition/cap/fanout 修复 | 不忽略 timing side effect，不与物理 DRC 混用 |
| Setup/hold margin | 原生保护其他检查 | 不用固定 margin 覆盖所有设计 |
| Power-aware ECO | 功耗约束和恢复 | 不只看 total power，需保留 breakdown |
| 物理感知 ECO | Buffer/site/location/RC 估计 | 不假设实现后位置完全一致 |
| GBA/PBA 与高保真选项 | L1/L2 多保真度评价 | 不静默改变前后分析口径 |
| Change list 导出 | 向 implementation 交付 plan | 必须附 plan/action ID 与 fidelity |

典型命令族仅作适配参考：

```tcl
fix_eco_timing -type setup ...
fix_eco_timing -type hold ...
fix_eco_drc -type max_transition ...
fix_eco_drc -type max_capacitance ...
fix_eco_drc -type max_fanout ...
fix_eco_power ...
```

实际参数由 `discover_capabilities()` 按版本和 license 发现，不允许硬编码未经验证的选项。

### 2.2 必须由 PACT-ECO 外部控制层扩展的能力

1. 统一 QoRContract 和跨工具指标口径；
2. 组合 repair plan、候选交互和共享 bottleneck 合并；
3. Shadow violation 与 Lookahead closure；
4. 动作模板、物理风险和预测不确定性；
5. 多 trial portfolio、动态 batch 和资源调度；
6. Implementation checkpoint、Continue/Rescue/Stop；
7. 历史残差检索与当前 design calibration；
8. Action-level execution fidelity；
9. Clean incumbent、独立验收与回滚；
10. Closure@1、Coverage、Saved Compute 等指标。

### 2.3 两档 DMSA 评价

**L1：候选搜索**

- Calibrated estimation；
- 根因聚类；
- 非法动作和明显 setup/hold/timing DRV 冲突过滤；
- 物理风险粗筛。

**L2：最终 repair plan**

- 全部激活 scenario；
- 与 signoff 一致的 SI、variation、CRPR、derating、PBA 口径；
- 对完整组合 change set 做 timing update；
- 检查受影响 fanin/fanout cone；
- 检查 shadow/lookahead paths；
- 保存所有 effort/options。

L1/L2 均不能替代最终 signoff。

---

## 3. 系统架构与状态机

### 3.1 组件

```text
DesignIntake / HealthChecker
HistoricalTrialStore / SimilarityRetriever / WarmStartCalibrator
RepairabilityGate
ActionTemplateLibrary / CandidateGenerator / CombinedPlanEvaluator
PortfolioPlanner / TrialOrchestrator
FlowOrchestratorAdapter / LocalOrchestrator / MockISFAdapter / ISFOrchestratorAdapter
ArtifactResolver / LocalArtifactStore / ISFArtifactStore
PTDMSAAdapter / ImplementationAdapter / RiskAdapter / SignoffAdapter
CheckpointObserver / EarlyExitController / RescueController
ResourceEstimator / ResourceLeaseManager / DiskRetentionManager
EngineerOverrideStore / PolicyPackManager / DiagnosticAdvisor
IndependentVerifier / IncumbentSelector / RollbackManager
MetricsReporter / JSONL EventLogger / SupportBundleExporter
```

### 3.2 Trial 状态机

```text
CREATED
  → PLANNED
  → DMSA_L1
  → DMSA_L2
  → READY_FOR_IMPLEMENTATION
  → APPLYING
  → LEGALIZING
  → ROUTING
  → EXTRACTING
  → SIGNOFF
  → ACCEPTED | REJECTED

APPLYING/LEGALIZING/ROUTING/EXTRACTING
  → RESCUE_PENDING（仅当残差可修且 rescue budget 足够）
  → DMSA_L2
  → READY_FOR_IMPLEMENTATION

任意非终态
  → STOPPED（确定性或高置信度早停）
  → FAILED（工具/状态错误）

PLANNED
  → ABSTAINED（不适合 one-pass）
```

约束：

- `ACCEPTED` 只能由 Verifier 设置；
- `STOPPED` 无最终 signoff 时必须 `censored=true`；
- 每个 trial 使用独立 checkpoint；
- 非 incumbent 终态必须回滚；
- 一个 trial 默认最多一次 rescue，配置可设为 0；
- Rescue 必须增加 `eco_flow_count`，不得隐藏额外实现成本。

### 3.3 物理 DRC 与 IR Drop 风险门

风险门是状态机之外的受控检查点，不改变既有迁移授权：

```text
DMSA_L2 → 候选风险门 → READY_FOR_IMPLEMENTATION
ROUTING / after_route checkpoint → 布线后风险门 → EXTRACTING
RESCUE_PENDING → DMSA_L2 → 候选风险门复评
```

每个 `RiskReport` 分别保存 `physical_drc`、`static_ir`、`dynamic_ir` 的风险分数、置信度、Continue／Stop／Abstain 建议、原因和模型版本。物理 DRC 仅表示 metal short、spacing、via 等物理设计规则违规；max transition、max capacitance、max fanout 统一称为 timing DRV，仍由 PTDMSA 负责分析。真实动态 IR 模型应使用 PTDMSA 到达时间窗口确定开关活动窗口。

`off／shadow／enforce` 分别表示关闭、仅记录和允许执行高风险停止。置信度低于 `min_confidence` 必须 Abstain 并回退传统实现与签核流程，不得伪造 clean。候选高风险必须在远程 implementation submit 前停止；布线后高风险必须在 extraction 前停止，并复用 cancel、release、rollback、censored 和审计路径。恢复至 `after_route` 后必须复评，rescue 不得绕过候选风险门。

任何风险预测都不得跳过最终 extraction、物理 DRC、STA／timing DRV、IREM signoff 或 Independent Verifier。当前 `MockRiskAdapter` 只使用公开 synthetic 特征与透明启发式，全部产物保持 `synthetic=true`；真实 AI 模型、真实 PDK／EDA／ISF 和模型校准不在当前已实现边界内。

---

## 4. 技术栈与仓库结构

### 4.1 技术栈

```text
Python >= 3.11
Pydantic v2：数据模型与校验
PyYAML：配置读取
Typer：CLI
pytest / pytest-cov：测试
SQLite 或 JSONL：Trial 与历史记录
concurrent.futures：Mock 并行调度
random.Random + 稳定哈希：确定性合成数据
```

MVP 不依赖 NumPy/SciPy、深度学习框架、LLM SDK 或真实 EDA 工具。若后续引入，必须隔离为可选依赖。

### 4.2 仓库结构

```text
pact-eco/
├── pyproject.toml
├── README.md
├── configs/
│   ├── default_contract.yaml
│   ├── default_run.yaml
│   └── trial_templates.yaml
├── fixtures/
│   ├── design_basic.yaml
│   ├── design_hold_conflict.yaml
│   ├── design_physical_fail.yaml
│   ├── mock_isf_trace.jsonl
│   └── history_seed.jsonl
├── handoff/
│   ├── handoff_manifest.json
│   ├── isf_integration_checklist.md
│   └── adapter_api_version.json
├── src/pact_eco/
│   ├── __init__.py
│   ├── cli.py
│   ├── models/
│   │   ├── manifest.py
│   │   ├── contract.py
│   │   ├── trial.py
│   │   ├── action.py
│   │   ├── qor.py
│   │   ├── orchestration.py
│   │   └── events.py
│   ├── artifacts/
│   │   ├── refs.py
│   │   ├── local_store.py
│   │   └── resolver.py
│   ├── orchestration/
│   │   ├── base.py
│   │   ├── local.py
│   │   ├── mock_isf.py
│   │   ├── isf.py
│   │   └── contract_tests.py
│   ├── adapters/
│   │   ├── base.py
│   │   ├── mock_dmsa.py
│   │   ├── mock_implementation.py
│   │   ├── mock_signoff.py
│   │   ├── primetime_dmsa.py
│   │   ├── implementation.py
│   │   └── signoff.py
│   ├── dmsa/
│   │   ├── candidates.py
│   │   ├── combined_plan.py
│   │   ├── action_templates.py
│   │   └── lookahead.py
│   ├── planner/
│   │   ├── feasibility.py
│   │   ├── templates.py
│   │   ├── portfolio.py
│   │   └── scheduler.py
│   ├── knowledge/
│   │   ├── store.py
│   │   ├── similarity.py
│   │   ├── residual.py
│   │   └── warm_start.py
│   ├── stopping/
│   │   ├── policy.py
│   │   ├── predictor.py
│   │   └── rescue.py
│   ├── resources/
│   │   ├── estimator.py
│   │   ├── leases.py
│   │   ├── scheduler.py
│   │   └── retention.py
│   ├── overrides/
│   │   ├── store.py
│   │   ├── scopes.py
│   │   └── validator.py
│   ├── ops/
│   │   ├── diagnostics.py
│   │   ├── support_bundle.py
│   │   ├── recovery.py
│   │   └── policy_packs.py
│   ├── verifier/
│   │   ├── verifier.py
│   │   ├── incumbent.py
│   │   └── rollback.py
│   ├── metrics/
│   │   ├── timing.py
│   │   └── report.py
│   └── utils/
│       ├── ids.py
│       ├── seed.py
│       ├── jsonl.py
│       └── weighted_stats.py
└── tests/
    ├── unit/
    ├── golden/
    ├── integration/
    └── replay/
```

### 4.3 运行产物

```text
runs/<run_id>/
├── manifest.resolved.yaml
├── contract.resolved.yaml
├── events.jsonl
├── trials/<trial_id>/trial_record.json
├── plans/<plan_id>.json
├── incumbent.json
├── metrics.json
└── summary.json
```

不得在 `src/` 中写运行数据。不得依赖绝对路径。

---

## 5. 核心数据模型

所有 Pydantic 模型默认 `extra="forbid"`，防止配置拼写错误被静默忽略。所有记录包含 `schema_version`。

### 5.1 模型清单

```text
DesignManifest
ScenarioSpec
BaselineQoR
QoRContract
HardConstraints
SelectionPolicy
TrialConfig
TrialTargets
LocalSoftBudgets
PhysicalPolicy
DMSAPolicy
RescuePolicy
ActionTemplate
ECOAction
RepairPlan
PlanEvaluation
CheckpointObservation
TrialRecord
ResidualRecord
DistributionEstimate
StopDecision
ResourcePolicy
ResourceEstimate
ResourceLease
EngineerOverride
PolicyPack
DiagnosticReport
SupportBundleManifest
ArtifactRef
FlowStageSpec
FlowRequest
FlowHandle
FlowObservation
ExecutionReceipt
OrchestratorCapabilities
HandoffManifest
Verdict
RunSummary
```

### 5.2 默认 QoRContract

```yaml
schema_version: "2.0"
contract_id: "clean_contract_v2"
units: {time: "ps", area: "um2", power: "mW", length: "um"}
scope:
  timing_checks: ["setup", "hold"]
  drc_checks: ["max_transition", "max_capacitance", "max_fanout"]
  scenarios: "all_active"
hard_constraints:
  setup: {margin_ps: 0.0, tns_target_ps: 0.0, nvp_target: 0}
  hold: {margin_ps: 0.0, tns_target_ps: 0.0, nvp_target: 0}
  new_drc_violations_max: 0
  area_increase_pct_max: 5.0
  total_power_increase_pct_max: 5.0
  leakage_power_increase_pct_max: 10.0
  unresolved_eco_actions_max: 0
  final_signoff_required: true
selection_policy:
  ordered_objectives:
    - "hard_constraints_satisfied"
    - "higher_min_setup_margin"
    - "higher_min_hold_margin"
    - "lower_total_power_increase"
    - "lower_area_increase"
    - "lower_physical_disruption"
    - "lower_eco_flow_count"
acceptance:
  early_accept_by_model_allowed: false
```

### 5.3 默认 RunConfig

```yaml
schema_version: "2.2"
run:
  seed: 20261224
  adapter: "mock"
  execution_backend: "local_mock"  # local_mock | local_direct | mock_isf | isf
  artifact_store: "local"         # local | isf
  orchestration_api_version: "1.0"
  max_trials: 6
  parallel_slots: 3
  stopping_mode: "shadow"  # off | shadow | enforce
  output_dir: "runs"
planner:
  initial_templates: ["default", "robust", "physical_safe"]
  enable_dynamic_supplement: true
  max_new_trials_per_round: 2
rescue:
  enabled: true
  max_flows_per_trial: 1
  allowed_actions: ["vt_swap", "low_disruption_sizing"]
  reserve_area_pct: 0.5
  reserve_power_pct: 0.5
models:
  residual_quantile: 0.95
  min_neighbor_confidence: 0.25
  early_stop_probability: 0.99
resources:
  profile: "balanced"  # mock | plan_only | minimal | balanced | closure_max | custom
  max_run_disk_gb: 1.0       # Mock 示例；真实运行必须显式设置
  max_total_cpu_hours: 2.0   # Mock 示例；真实运行必须显式设置
  max_wall_minutes: 30
  max_ram_gb: 4
  max_parallel_trials: 2
  max_dmsa_workers: 1
  max_implementation_jobs: 0
  max_signoff_jobs: 0
  license_tokens: {"mock": 1}
  on_exhausted: "STOP_NEW_AND_FINISH_CURRENT"
  retention_days: 7
  history_db_max_gb: 0.5
  preserve_on_cleanup: ["baseline", "incumbent", "verdict", "audit_logs"]
ux:
  progress_verbosity: "summary"  # quiet | summary | detailed | debug
  require_approval_for: ["enforce_stopping", "hard_contract_change", "global_override"]
  support_bundle_max_mb: 100
  support_bundle_include_raw_db: false
upgrades:
  active_policy_pack: "builtin-v1"
  apply_to: "new_trials_only"
  canary_trials: 1
  allow_network: false
```

### 5.4 TrialConfig 必填字段

```text
trial_id / baseline_id / config_source / seed
setup_margin_ps / hold_margin_ps / near_critical_margin_ps / lookahead_margin_ps
area_power_buffer_displacement_budgets
allowed_methods
physical_policy
dmsa_policy
rescue_policy
runtime_budget
model_versions
```

### 5.5 ECOAction 与 ActionTemplate

`ActionTemplate` 至少包含：

```text
action_type
old/new cell compatibility
same_footprint / same_pin_geometry
predicted timing effects by scenario/check
area/leakage/dynamic/total power cost
new_nets / displacement / reroute estimates
implementation failure prior
prediction uncertainty
allowed rescue usage
```

`ECOAction` 至少包含：

```text
action_id / plan_id / action_type / target_group
predicted_effects
predicted_costs
physical_risk
uncertainty
execution_status
actual_execution_fields
```

执行状态枚举：

```text
pending
fully_applied
applied_with_substitution
applied_with_displacement
partially_applied
failed
```

### 5.6 TrialRecord 必填字段

```text
Identity：run/iteration/trial/plan/baseline ID
Config：完整 TrialConfig、QoRContract hash、工具与模型版本
DMSA：候选数、内部迭代数、L1/L2 结果、shadow/lookahead 结果
Execution：实际动作、fidelity、displacement、checkpoint QoR、成本
Decision：Continue/Rescue/Stop 历史、原因、概率、模型版本
Final：signoff 引用、verdict、rollback、censored、synthetic
```

---

## 6. 核心算法契约

### 6.1 动作风险评分

默认可预测性先验：

```text
A：同 footprint/pin geometry VT swap
B：低扰动等价 sizing
C：需 legalization 的 sizing
D：buffer removal/bypass
E：buffer/delay/inverter-pair insertion
F：复杂 clock/SI ECO（MVP 禁用）
```

评分：

<REDACTED_PATH>
Score(c)=LCB(<REDACTED_PATH> Slack_c)-<REDACTED_PATH> PowerCost_c-<REDACTED_PATH> AreaCost_c-<REDACTED_PATH> PhysicalRisk_c-<REDACTED_PATH> Uncertainty_c
<REDACTED_PATH>

若 VT swap 与 buffer 的稳健收益接近，优先 VT swap；若 leakage/hold 风险超限则不得优先。长 net RC 主导时允许 buffer 胜出。

### 6.2 Shadow 与 Lookahead

最终 plan 必须检查：

```text
V0：当前 violating paths
V1：near-critical 或修复后预计 violating 的路径
V2：修完 V0+V1 后可能成为下一层瓶颈的路径
```

MVP 要求 V0、V1 全保护；V2 只计算风险并限制恶化，不要求无条件预修。避免过度修复。

### 6.3 组合 plan

禁止：

<REDACTED_PATH>
<REDACTED_PATH> Slack_{plan}=<REDACTED_PATH> Slack_c
<REDACTED_PATH>

作为最终结论。`CombinedPlanEvaluator` 必须考虑：

- 同一 target 多动作的交互；
- 共享 cell/net 的重复覆盖；
- Setup/hold 双向影响；
- 前一级输入电容与后一级 slew；
- 物理风险和实现残差；
- Shadow/lookahead paths。

Mock 中采用确定性 interaction penalty；真实流程中调用 PT-DMSA 完整组合 timing update。

### 6.4 鲁棒 margin

残差定义：

<REDACTED_PATH>
<REDACTED_PATH>
<REDACTED_PATH>

正数表示预测偏乐观。初始 margin：

<REDACTED_PATH>
m=Q_{weighted}(<REDACTED_PATH>
<REDACTED_PATH>

按 action、scenario、fidelity、physical risk 分桶；样本不足时回退到 global prior 并扩大区间。

### 6.5 Rescue 预算

<REDACTED_PATH>
B_{total}=B_{initial}+B_{rescue}
<REDACTED_PATH>

Rescue 只允许高可预测性动作。以下情况不得 rescue：

- 全局硬约束已不可恢复；
- Change-set fidelity 失败；
- 需要大规模 CTS/RTL/布线重构；
- 超过 `max_flows_per_trial`；
- 残差超出 rescue predictor 的覆盖范围。

### 6.6 历史 Warm Start

检索单元：

```text
Design × Scenario × Violation Structure × ECO Config × Action Mix × Implementation State
```

硬过滤：指标定义、单位、scenario 口径、SI/variation/PBA、工具版本兼容性和数据时间合法性。

相似度：

<REDACTED_PATH>
d^2=w_d d_{design}^2+w_s d_{scenario}^2+w_v d_{violation}^2+w_p d_{physical}^2+w_<REDACTED_PATH> d_{config}^2,
<REDACTED_PATH> w_i=e^{-d_i^2/<REDACTED_PATH>
<REDACTED_PATH>

MVP 使用标准化数值特征和类别精确/不匹配距离。最近邻距离过大时：

- 降低 `neighbor_confidence`；
- 收缩到 global prior；
- 扩大预测区间；
- 强制保留默认 baseline trial。

当前 design 只校准 bias、scale 和 scenario offset，不做全模型微调。

### 6.7 Portfolio Planner

MVP 配置模板：

| 模板 | 目的 |
|---|---|
| `default` | 默认 PT-DMSA 行为与预算 |
| `robust` | 较高 setup/hold margin，允许更多资源 |
| `physical_safe` | 限制 buffer/displacement，优先 VT/sizing |
| `power_safe` | 更严格 leakage/total power 预算 |
| `hold_safe` | 更高 hold 保护 margin |
| `exploratory` | 与已选配置距离较大的可行配置 |

配置生成必须先做可行性过滤，不能独立随机 target 和 tolerance。全局硬约束与 trial 局部软预算分开保存。

初始默认启动 `default + robust + physical_safe`；其余配置根据运行状态动态补充。`max_trials` 是预算上限，不是必须运行数量。

停止启动新 trial：已有 clean incumbent 且新增 run 期望改善不足、达到预算、或 repairability gate 判定继续无意义。

### 6.8 Continue／Rescue／Stop

确定性 Stop：

- 必需动作失败且不可恢复；
- 面积/物理硬约束不可恢复；
- Fatal error；
- Change-set fidelity 违反硬合同；
- 非法状态或数据口径不一致。

概率 Stop 仅在 `stopping_mode=enforce` 时执行：

<REDACTED_PATH>
P_{valid}(X_t)<<REDACTED_PATH>
<REDACTED_PATH>

或已有 incumbent 时，当前 run 显著优于 incumbent 的概率低于阈值。`shadow` 只记录建议，不改变 run。

Rescue：当前未通过，但 residual 位于 rescue 模型覆盖范围、budget 足够且动作符合白名单。

没有 clean incumbent 时，概率 Stop 必须更保守。任何模式都不允许 early accept。

### 6.9 Verifier

```pseudo
verify(trial):
    require final_signoff_complete
    require scenario_set_matches
    require metric_definitions_hash_matches
    require tool_and_model_provenance_present
    require all_global_hard_constraints_satisfied
    require change_set_fidelity_satisfied
    return ACCEPT
```

只有满足全部条件后才能成为 incumbent。Incumbent 按 QoRContract 的有序目标比较，不使用隐藏加权分数。

---

## 7. Mock 行为规范

### 7.1 数据隔离

Mock 必须划分两个信息域：

```text
Planner 可见：
    baseline reports、L1/L2 predictions、checkpoint observations、历史数据

仅 Mock truth 可见：
    hidden signoff truth、真实 interaction、真实 implementation residual
```

Planner 不得读取 hidden truth。Mock Signoff 才能揭示最终真实 QoR。

### 7.2 Endpoint 数据

每个 synthetic endpoint 至少包含：

```yaml
endpoint_id: "ep_001"
shared_group: "driver_001"
scenario_slacks:
  func_ss: {setup: -80.0, hold: 40.0}
  func_ff: {setup: 20.0, hold: -15.0}
root_cause:
  cell_delay: 0.55
  net_delay: 0.25
  input_slew: 0.10
  clock_skew: 0.05
  si_delta: 0.05
physical:
  congestion: 0.4
  available_site: 0.7
  displacement_risk: 0.2
```

Fixture 可覆盖 endpoint、scenario、历史 residual 和实现失败模式，不必模拟真实晶体管或网表。

### 7.3 候选生成规则

- `cell_delay` 主导：生成 VT swap 和 sizing；
- `net_delay/input_slew` 主导：生成 buffer 与 sizing；
- Hold 不足：生成 delay/buffer 或慢 cell；
- 同一 `shared_group` 生成共享候选，避免每个 endpoint 重复修复；
- Clock skew 主导超过配置阈值：返回 abstain/escalate，不生成大量数据 buffer。

### 7.4 预测与真实效果

每个 action 具有：

```text
predicted_effect：Planner 可见
hidden_actual_effect：Mock truth 使用
prediction_residual：由 fixture + 稳定随机种子生成
interaction_penalty：同 target 多动作非独立
physical_residual：随 checkpoint 逐步揭示
```

确定性要求：

- 随机种子由 `run_seed/trial_id/action_id/checkpoint` 经 SHA-256 派生；
- 禁止直接使用 Python 内置 `hash()`；
- 并行调度不得改变最终数值；
- 同一 fixture 和 seed 的事件顺序必须可复现。

### 7.5 组合交互

Mock 可采用：

<REDACTED_PATH>
G_{combined}=<REDACTED_PATH> G_i-<REDACTED_PATH>
<REDACTED_PATH>

其中 <REDACTED_PATH> 对同 target、同 shared group 或同 net 的动作较大。该公式只用于测试组合验证逻辑，不代表真实 PT 数学模型。

### 7.6 Implementation checkpoints

```text
after_apply：暴露动作执行状态和 substitution
after_legalization：暴露 displacement、面积和部分物理残差
after_route：暴露 wirelength、大部分 RC residual 和功耗
after_extraction：暴露最终 RC/SI 修正
after_signoff：揭示完整 hidden truth
```

Checkpoint 必须逐步增加信息，不得提前把最终 truth 全部泄漏给 Planner。

### 7.7 Mock Signoff

- 对所有 scenario/check 计算最终 slack 和 DRC；
- 计算 area/power/displacement/eco_flow_count；
- 输出带 `synthetic=true` 的 `SignoffResult`；
- 不直接修改 verdict；
- Verifier 独立根据 QoRContract 验收。

### 7.8 必备故障注入

- Setup 改善但 hold 退化；
- Buffer legalization failure；
- Cell substitution；
- Power 超限；
- Area 超限；
- 组合收益低于独立估计；
- Near-critical path 新增违例；
- Rescue 成功和 rescue 失败；
- 无相似历史邻居；
- DMSA capability 缺失；
- 早停建议正确和潜在误杀案例。

---

## 8. Adapter 接口

```python
class PTDMSAAdapter(Protocol):
    def discover_capabilities(self, manifest) -> dict: ...
    def validate_baseline(self, manifest) -> HealthReport: ...
    def extract_baseline_features(self, manifest) -> dict: ...
    def generate_candidates(self, config, priors) -> list[ECOAction]: ...
    def evaluate_candidate(self, action, fidelity: str) -> PlanEvaluation: ...
    def evaluate_combined_plan(self, plan, fidelity: str) -> PlanEvaluation: ...
    def export_change_set(self, plan) -> ChangeSet: ...

class ImplementationAdapter(Protocol):
    def preflight(self, change_set, policy) -> PreflightReport: ...
    def apply(self, change_set, checkpoint) -> str: ...
    def legalize(self, job_id) -> str: ...
    def route(self, job_id) -> str: ...
    def extract(self, job_id) -> str: ...
    def observe_qor(self, job_id, checkpoint) -> CheckpointObservation: ...
    def get_action_fidelity(self, job_id) -> list[ECOAction]: ...
    def stop(self, job_id, reason) -> None: ...

class SignoffAdapter(Protocol):
    def run_full_signoff(self, implementation_db, contract) -> SignoffResult: ...
```

真实 adapter 未配置时必须抛出带明确补救说明的 `AdapterNotConfiguredError`，不得返回 Mock 数据。

`discover_capabilities()` 至少返回：

```yaml
fix_eco_timing: false
fix_eco_drc_types: []
fix_eco_power: false
setup_hold_margin: false
power_aware_options: []
physical_modes: []
pba_modes: []
si_support: false
clock_eco_support: false
load_cell_support: false
licenses: []
```

不支持的能力必须降级或 abstain。

---

## 9. CLI 合约

```bash
# 环境、配置和 adapter 能力检查
pact-eco doctor --manifest fixtures/design_basic.yaml --adapter mock

# 校验 baseline 与 QoR 口径
pact-eco baseline --manifest fixtures/design_basic.yaml --contract configs/default_contract.yaml

# 仅生成 repair portfolio 和组合 plan
pact-eco plan --manifest fixtures/design_basic.yaml --config configs/default_run.yaml

# 完整 Mock iteration
pact-eco run --manifest fixtures/design_basic.yaml --contract configs/default_contract.yaml --config configs/default_run.yaml

# Shadow stopping
pact-eco run --manifest fixtures/design_basic.yaml --stopping-mode shadow

# 历史回放，不修改真实状态
pact-eco replay --history fixtures/history_seed.jsonl --policy configs/default_run.yaml

# 独立复验
pact-eco verify --run runs/<run_id> --trial <trial_id>

# 回滚指定 trial
pact-eco rollback --run runs/<run_id> --trial <trial_id>

# 检查本地或公司编排后端能力
pact-eco orchestrator doctor --backend mock_isf
pact-eco orchestrator contract-test --backend mock_isf

# 导出无敏感数据的公司集成交接包
pact-eco handoff export --out handoff_package/

# 重放标准化异步编排 trace
pact-eco replay --trace fixtures/mock_isf_trace.jsonl
```

统一要求：

- 成功返回 0；配置错误返回 2；adapter 未配置返回 3；Verifier reject 返回 4；内部错误返回非零；
- 写 `events.jsonl`、TrialRecord 和 RunSummary；
- 保存 seed、config hash、model/tool 版本；
- 支持从 checkpoint 恢复；
- `plan` 和 `replay` 不得修改 baseline；
- 模型预测通过不得跳过 signoff。

---

## 10. Kimi Work 里程碑任务卡

### M0：仓库、模型与确定性基础设施

**目标：**建立可安装、可测试的代码骨架。

**实现：**

1. 创建 `pyproject.toml`、包结构、配置和 fixtures；
2. 实现第 5 节 Pydantic 模型和 `extra="forbid"`；
3. 实现稳定 ID、seed、JSONL、weighted quantile；
4. 实现 CLI 入口和统一退出码；
5. 实现 `TrialStatus` 状态机和非法迁移检查；
6. 实现 ResourcePolicy、EngineerOverride、PolicyPack、DiagnosticReport 基础模型；
7. 实现 ArtifactRef、FlowRequest、FlowObservation、ExecutionReceipt 和 HandoffManifest；
8. 实现稳定错误码、配置错误定位和恢复建议字段；
9. 校验资源档位、`unlimited/null` 非法硬上限及 `allow_network=false` 默认值；
10. 校验 Core 不 import ISF SDK、不依赖绝对路径，默认 `execution_backend=local_mock`。

**测试：**

- 配置缺字段/多字段报错；
- 同输入生成同 ID/seed；
- Weighted quantile 小样本与空样本处理；
- 非法状态迁移抛错；
- 非有限资源上限、非法 override scope 和不兼容 policy pack 被拒绝；
- `pytest` 可运行。

**DoD：**`pip install -e .[dev]` 与 `pytest` 成功，CLI `doctor --help` 可用。

### M1：Mock DMSA、候选与组合 Plan

**目标：**跑通 baseline → candidates → L1/L2 plan。

**实现：**

1. 实现 endpoint fixture 读取与 root-cause candidate generation；
2. 实现 action templates 和风险评分；
3. 实现 shared group 合并；
4. 实现 L1/L2 信息隔离；
5. 实现组合 interaction、shadow V1 和 lookahead V2 风险；
6. 实现 change set 导出；
7. 实现用户动作白名单和区域排除，禁止候选生成器越权使用动作；
8. 实现 plan explain 摘要：根因、动作、预测区间、QoR 副作用和替代方案。

**测试：**G01—G07、G15、G35。

**DoD：**`pact-eco plan` 生成确定性 RepairPlan；无法修复时返回 abstain 原因；无 hidden truth 泄漏。

### M2：Trial 编排、Checkpoint、Verifier 与回滚

**目标：**完成单 trial 和基本多 trial 闭环。

**实现：**

1. 实现 Mock Implementation/Signoff；
2. 实现独立 checkpoint；
3. 实现 action fidelity；
4. 实现 Verifier、incumbent 和 rollback；
5. 实现 events/TrialRecord/RunSummary；
6. 实现崩溃安全 journal、幂等 resume/recover 和启动 reconciliation；
7. 实现诊断报告、recovery command 和安全模式；
8. 实现 LocalOrchestrator、LocalArtifactStore、MockISFAdapter 和共享编排契约测试；
9. 实现幂等 submit、事件去重/排序、TERMINAL_UNKNOWN 和 ArtifactRef hash 校验；
10. 验证异常/取消路径不留下孤儿进程或锁。

**测试：**G10、G18、G20、G24、G33、G39—G44、G47，以及并行结果确定性。

**DoD：**`pact-eco run` 完整执行；只有 Verifier 能设置 ACCEPTED；失败 trial 不污染 baseline。

### M3：Portfolio 与动态资源调度

**目标：**从固定单 plan 升级为互补 trial portfolio。

**实现：**

1. 实现六类 trial templates；
2. 实现 target/tolerance 可行性过滤；
3. 默认启动三个初始模板；
4. 实现并行 slots、max_trials 和动态补充；
5. 实现 incumbent 后停止低价值新 run；
6. 统计已消耗 trial 和计算成本；
7. 实现 ResourceEstimator、资源档位、耗尽行为和启动前预算拒绝；
8. 实现 license/machine lease、heartbeat、释放和 reconciliation；
9. 实现 disk 上限、保留对象和降级顺序，禁止自动放宽合同；
10. 实现 PACT lease 与 orchestrator 队列/资源状态的映射，ISF 排队时间计入 wall-time。

**测试：**G09、G16、G17、G21、G23、G25、G26、G46；验证局部软目标不等于全局失败。

**DoD：**同 seed 下 portfolio 可复现；不超过 max_trials 和任何资源上限；早停释放 slot/lease 后可补充新 trial；资源不足时给出用户可执行的降级建议。

### M4：Checkpoint 早停与 Rescue

**目标：**实现 Continue/Rescue/Stop 三态控制。

**实现：**

1. 实现确定性 Stop；
2. 实现 DistributionEstimate 和 shadow 概率建议；
3. 实现可配置 enforce；
4. 实现 rescue budget、白名单和最多一次 rescue；
5. 实现 censored 语义；
6. 实现 Saved Compute 统计；
7. 将 rescue 的 disk/license/CPU/wall-time 纳入同一 lease 与硬预算；
8. 验证 stop/rescue/崩溃路径均释放或保留正确的资源。

**测试：**G08、G14、G17、G37，以及 rescue 成功/失败、超过 rescue 次数、无 budget。

**DoD：**Shadow 不改变 run；无最终 signoff 的 stopped run 不被标为真实失败；rescue 增加 eco_flow_count。

### M5：历史数据库与 Warm Start

**目标：**利用历史 residual 和当前 design baseline 校准。

**实现：**

1. 实现 JSONL/SQLite TrialStore；
2. 实现硬过滤、相似距离和邻居权重；
3. 实现动作级 residual 分桶；
4. 实现 weighted quantile margin；
5. 实现 global → neighbor → current-design shrinkage；
6. 实现低置信度回退默认 baseline；
7. 实现 EngineerOverride 的 scope、优先级、审批、TTL、dry-run、revoke 和审计；
8. 实现人工 bias/margin/action-mask 校正及 active plan 强制 L2 recheck；
9. 实现人工校正沉淀为当前 design calibration，禁止直接修改全局模型。

**测试：**G11—G13、G19、G27—G29；leave-one-design-out 和 project-family 泄漏检查。

**DoD：**无历史数据可运行；相似邻居能改变 margin/portfolio；不相似邻居不会强行迁移。

### M6：指标、回放与全量验收

**目标：**形成可评估的 Mock 研究闭环。

**实现：**

1. 实现 Closure@1、OverallClosure@1、Eligible Coverage；
2. 实现 Trials-to-Closure、Rollback Rate、Residual WNS/TNS/NVP；
3. 实现 residual MAE/P90/P95 和区间覆盖率；
4. 实现 False-Termination Rate、Wrong-Continue Cost、Saved Compute；
5. 实现固定 N 与动态 portfolio 对比；
6. 实现 warm-start/global-only/current-only 等消融配置；
7. 实现 PolicyPack 校验、shadow/canary/promote/rollback 和 trial 版本 pin；
8. 实现 support bundle、retention/gc、资源估算与实际偏差报告；
9. 实现诊断手册、review/explain/resume/recover CLI 的用户体验测试；
10. 实现 handoff package、依赖锁、敏感信息/公司路径扫描和跨目录复现；
11. 实现 local_mock 与 mock_isf 的归一化结果对比及共享契约回归。

**测试：**G01—G50 全量、CLI 集成、重复运行一致性。

**DoD：**G01—G50 与 `pytest --cov=src/pact_eco` 通过；`pact-eco replay` 输出完整 metrics；诊断、override、升级回退、资源回收、support bundle、MockISF 和 handoff 复现均可实际执行；所有 synthetic 标记正确。

### M7：真实工具与 ISF 适配器准备（本地不执行真实 run）

**目标：**完成环境无关接口、MockISF 和交接准备，防止 Mock 与真实能力混淆。

**实现：**

1. 完成 EDA 与 Orchestrator capability schema；
2. 完成真实 adapter 方法、错误码和 `AdapterNotConfiguredError`；
3. 完成 `ISFOrchestratorAdapter` 中立实现骨架，但不填写任何真实内部 API；
4. 编写工具版本/license/指标口径/资源成本采集清单；
5. 提供真实数据脱敏、manifest 映射校验和私有 mapping pack 接口；
6. 定义真实工具异常日志到稳定错误码、诊断建议和安全恢复命令的映射；
7. 明确真实数据库 ArtifactRef、保留、清理和进程归属；
8. 生成 handoff package、adapter API version、未决 ISF 映射清单和交接复现报告。

**DoD：**无工具时明确失败并提示配置；不得返回 synthetic 结果冒充真实结果；本地 MockISF 契约测试通过；交接包不含敏感数据且可在新目录复现。

---

## 11. Golden 测试矩阵

| ID | 场景 | 预期结果 | 里程碑 |
|---|---|---|---|
| G01 | 低扰动 VT swap 可修 setup | VT 优先且组合验证通过 | M1 |
| G02 | 长 net，VT 收益不足 | Buffer 胜出并计物理风险 | M1 |
| G03 | Setup 修复导致 hold 退化 | 拒绝或替换动作 | M1 |
| G04 | 小 hold 缺口 | 低代价 delay/慢 cell 修复 | M1 |
| G05 | 多 endpoint 共享 bottleneck | 合并候选，避免重复修复 | M1 |
| G06 | Near-critical path 被破坏 | Shadow protection 拦截 | M1 |
| G07 | 组合收益低于独立估计 | L2 发现并重规划 | M1 |
| G08 | 不可恢复 power 超限 | Stop 并释放资源 | M4 |
| G09 | 只超局部软目标 | 不直接判真实失败 | M3 |
| G10 | Legalization failure | 回滚并记录 fidelity failure | M2 |
| G11 | 有相似历史邻居 | 改变 margin/初始 portfolio | M5 |
| G12 | 无可靠历史邻居 | 降低置信度，保留 baseline | M5 |
| G13 | 当前 design 有系统 bias | 校准后 residual 中心改善 | M5 |
| G14 | Stopped run 无最终 label | `censored=true` | M4 |
| G15 | DMSA capability 缺失 | 降级或 abstain | M1/M7 |
| G16 | 已有 clean incumbent | 停止低价值新 run | M3 |
| G17 | 无 clean incumbent | 概率 Stop 更保守 | M3/M4 |
| G18 | 预测 clean 但 signoff 失败 | Verifier 拒绝并回滚 | M2 |
| G19 | 历史指标口径不同 | 硬过滤，不进入训练 | M5 |
| G20 | 同 seed 重复运行 | 结果与日志可复现 | M2/M6 |
| G21 | 启动估算超过用户硬预算 | 拒绝启动并给出降档选项 | M3 |
| G22 | `null/unlimited` 资源上限或非法 profile | 配置校验失败 | M0 |
| G23 | 正常与异常终态 | License/lease 均正确释放 | M3 |
| G24 | Legalization 期间模拟崩溃 | 无孤儿 job，安全恢复或保留现场 | M2 |
| G25 | Disk 达限 | 停止新 trial，保护 baseline/incumbent/audit | M3 |
| G26 | License 暂不可用且允许降级 | 未实施前转 plan-only 或按预算退出 | M3 |
| G27 | Scoped residual override | Dry-run 可预览，生效后 active plan 重新 L2 | M5 |
| G28 | Override 试图放宽硬合同 | 拒绝，要求新合同和完整 signoff | M5 |
| G29 | Override 过期或 revoke | 自动失效且保留审计 | M5 |
| G30 | PolicyPack shadow/canary | 只影响指定新 trial，旧 trial 版本不变 | M6 |
| G31 | PolicyPack 回退 | 恢复前一版本，后续 trial 使用回退版 | M6 |
| G32 | Support bundle 含敏感路径/过大 | 脱敏并限制大小，生成 manifest | M6 |
| G33 | 工具或资源故障 | 输出稳定错误码、影响、建议与恢复命令 | M2/M6 |
| G34 | GC dry-run 与受保护对象 | 不删除文件，不清理受保护状态 | M6 |
| G35 | 用户禁止 buffer/指定区域 | 候选和 plan 均不越权 | M1 |
| G36 | 未授权联网升级 | 默认拒绝，无后台下载 | M6/M7 |
| G37 | Rescue 消耗额外资源 | 计入同一硬预算并正确释放 lease | M4 |
| G38 | 资源估算与实际偏差 | RunSummary 完整记录并用于后续校准 | M6 |
| G39 | 家庭本地运行 | 0 真实 license，仓库无公司敏感数据 | M0/M2 |
| G40 | 同一 fixture 在 local_mock 与 mock_isf 运行 | 归一化 plan/verdict/metrics 语义一致 | M2 |
| G41 | 重复提交同一 idempotency key | 不重复执行 apply，不创建重复逻辑 job | M2 |
| G42 | 重复或乱序 callback | 去重/排序或暂停诊断，不错误推进状态 | M2 |
| G43 | ISF 状态无法确认 | 进入 TERMINAL_UNKNOWN，不盲目重试 | M2 |
| G44 | Artifact backend 切换或 hash 不匹配 | Resolver 正确处理；不匹配时拒绝使用 | M2 |
| G45 | ISF capability 缺失 | 给出明确缺失项和降级方案，不生成伪调用 | M7 |
| G46 | ISF 排队超过 wall-time | 按预算退出并释放本地 reservation | M3 |
| G47 | Cancel/release 状态不确定 | 进入 reconciliation，不假设远端已释放 | M2/M3 |
| G48 | Handoff 前敏感信息扫描 | 无凭据、内部 URL、公司路径或真实设计标识 | M6 |
| G49 | Trace 指标口径或 artifact hash 不一致 | 拒绝 replay 并输出可操作诊断 | M6 |
| G50 | 新目录导入 handoff package | 测试和 Mock run 可复现，共享契约测试通过 | M6/M7 |

每个 Golden 测试必须验证状态、关键数值、事件和最终产物，不只检查“未抛异常”。

---

## 12. 指标与验收

### 12.1 必报指标

```text
Closure@1 / OverallClosure@1 / Eligible Coverage / Abstain Rate
Trials-to-Closure / Rollback Rate / Residual WNS-TNS-NVP@1
CPU Hours / Wall Time / Saved Compute / Wrong-Continue Cost
Residual MAE-P90-P95 / Interval Coverage / False-Termination Rate
Power / Area / Buffer / Displacement / Eco Flow Count
Peak Disk / CPU / RAM / Workers / Licenses / Machines
Queue Time / Lease Expiry / Orphan Job Count / Reclaimed Disk
Resource Estimate Error / Override Lead Time / Upgrade-Rollback Time
Diagnostic Recovery Success / Support Bundle Size / Redaction Failures
```

### 12.2 Mock MVP 验收命令

```bash
python -m pytest
pact-eco doctor --manifest fixtures/design_basic.yaml --adapter mock
pact-eco plan --manifest fixtures/design_basic.yaml --config configs/default_run.yaml
pact-eco run --manifest fixtures/design_basic.yaml --contract configs/default_contract.yaml --config configs/default_run.yaml
pact-eco replay --history fixtures/history_seed.jsonl --policy configs/default_run.yaml
```

### 12.3 功能发布门禁

- G01—G50 全部通过；
- 同 seed 重复运行结果一致；
- 无 hidden truth 泄漏；
- 无未经验证的 clean 接受路径；
- 所有 stopped/censored/rollback 语义正确；
- 无历史数据、无邻居、无真实工具均可安全降级；
- 所有 Mock 结果带 `synthetic=true`；
- 真实 adapter 未配置时明确失败；
- 所有异常、取消和崩溃路径均可诊断，且不留下孤儿 job、过期 lease 或不受控临时文件；
- 所有人工 override 均有作用域、审批、TTL、审计、dry-run 和回退；
- 所有资源档位和硬上限均被调度器强制执行，资源耗尽时不自动放宽 QoRContract；
- PolicyPack 升级经过兼容性检查、shadow/canary，可一键回退且进行中的 trial 版本不被静默改变；
- Support bundle 默认脱敏、限大小，GC 默认 dry-run；
- Core 不依赖 ISF SDK、公司绝对路径或内部配置，local_mock 与 mock_isf 使用同一业务语义；
- 所有 submit/cancel/resume/retry 均满足幂等和终态确认要求，TERMINAL_UNKNOWN 不盲目重试；
- Handoff package 不含公司敏感数据，能在新目录复现测试和 Mock run；
- 真实 ISF 集成只能按 C0—C6 灰度推进，不得从本地 Mock 直接跳到生产写操作。

### 12.4 真实研究发布门禁

Mock 通过不代表真实课题完成。真实发布还要求：

- 默认 PT-DMSA baseline 对比；
- 相同外部预算下 Closure@1、TAT 和计算成本对比；
- 最终真实 P&R、RC extraction 和全场景 signoff；
- Leave-one-design-out 或 project-family-out；
- 早停 replay → shadow → enforce 灰度；
- 报告 PPA/physical 开销和适用边界。

---

## 13. 环境无关的编排与 ISF 集成接口

### 13.1 控制面与数据面分离

Core 只能依赖以下抽象，不得直接依赖 ISF SDK、内部路径或某个 EDA tool 的命令行：

```text
Control plane：
    FlowOrchestratorAdapter
    submit / observe / checkpoint / cancel / resume / heartbeat / release

Data plane：
    ArtifactResolver
    resolve / put / get_metadata / verify_hash / retain / release

EDA semantics：
    PTDMSAAdapter / ImplementationAdapter / SignoffAdapter
    提供候选、组合评价、实现和 signoff 的领域语义
```

支持四种执行模式：

| 模式 | 编排 | EDA | 用途 |
|---|---|---|---|
| `local_mock` | LocalOrchestrator | Mock adapters | 本地功能开发与测试 |
| `mock_isf` | MockISFAdapter | Mock adapters + 模拟异步事件 | 本地 ISF 契约测试 |
| `local_direct` | LocalOrchestrator | 真实 tool adapters | 公司内有直接工具权限时可选 |
| `isf` | ISFOrchestratorAdapter | 内部 ISF ECO flow | 公司标准集成路径 |

Core 的 RepairPlan、QoRContract、TrialRecord、Verifier 和 metrics 不得因模式切换而改变语义。

### 13.2 ArtifactRef

Core 不传递本地文件路径，统一使用：

```yaml
artifact_id: "art_001"
artifact_type: "change_set"  # baseline | change_set | checkpoint | rc_db | signoff_report | log
backend: "local"             # local | isf
locator: "relative/or/remote/reference"
hash: "SHA256..."
size_bytes: 0
schema_version: "1.0"
confidentiality: "synthetic" # synthetic | internal | restricted
retention:
  retain_until: "TIMESTAMP"
  protected: false
```

`locator` 只能由对应 ArtifactStore 解释。Core 不得拼接、假设或暴露公司路径。切换 backend 时必须验证 artifact type、hash、schema 和 confidentiality。

### 13.3 FlowRequest

```yaml
request_id: "freq_trial002_stage03_attempt00"
run_id: "run_001"
trial_id: "trial_002"
plan_id: "plan_002"
idempotency_key: "run_001/trial_002/after_route/attempt_00"
baseline_ref: "art_baseline"
change_set_ref: "art_change_002"
contract_hash: "SHA256..."
stages:
  - stage_id: "apply"
    stage_type: "ECO_APPLY"
    input_refs: ["art_baseline", "art_change_002"]
    output_requirements: ["execution_receipt", "action_fidelity"]
  - stage_id: "legalize"
    stage_type: "LEGALIZE"
    input_refs: ["art_apply_db"]
    output_requirements: ["checkpoint_qor", "checkpoint_db"]
checkpoint_map:
  after_apply: "apply"
  after_legalization: "legalize"
resource_policy_ref: "resource_trial002"
callback_policy:
  events: ["stage_started", "checkpoint_qor", "stage_finished", "stage_failed"]
  allow_out_of_order: false
labels:
  synthetic: true
```

该结构是平台中立契约，不代表公司内部 ISF 的真实字段。公司侧 C0 阶段负责映射。

### 13.4 FlowOrchestratorAdapter

```python
class FlowOrchestratorAdapter(Protocol):
    def discover_capabilities(self) -> OrchestratorCapabilities: ...
    def validate_request(self, request: FlowRequest) -> DiagnosticReport: ...
    def submit(self, request: FlowRequest) -> FlowHandle: ...
    def get_status(self, handle: FlowHandle) -> str: ...
    def get_observation(self, handle: FlowHandle, checkpoint: str) -> FlowObservation: ...
    def list_artifacts(self, handle: FlowHandle) -> list[ArtifactRef]: ...
    def get_execution_receipt(self, handle: FlowHandle) -> ExecutionReceipt: ...
    def heartbeat(self, handle: FlowHandle) -> None: ...
    def cancel(self, handle: FlowHandle, reason: str) -> str: ...
    def resume(self, handle: FlowHandle, checkpoint: str) -> FlowHandle: ...
    def release(self, handle: FlowHandle) -> None: ...
```

返回状态必须归一化为：

```text
SUBMITTED / QUEUED / RUNNING / CHECKPOINT_READY
SUCCEEDED / FAILED / CANCELLED / PAUSED / TERMINAL_UNKNOWN
```

`TERMINAL_UNKNOWN` 表示平台无法确认真实 ISF 状态，禁止盲目重试或重复 apply，必须先 reconciliation。

### 13.5 幂等、事件与恢复

- `submit` 必须支持 `idempotency_key`；重复提交返回同一逻辑 job 或明确冲突，不得重复执行 ECO apply。
- 每个 stage 保存 `attempt`，只有幂等且已确认未执行成功的 stage 才允许自动重试。
- 回调事件带 `event_id/job_id/stage_id/sequence/timestamp/checkpoint/hash`；重复事件可去重。
- 乱序事件默认进入诊断并暂停状态推进；若 ISF 支持乱序，必须按 sequence 重排，不能按到达时间推进。
- `cancel` 返回 `CANCELLED/TERMINAL_UNKNOWN`；不得仅凭本地请求成功就假设远端资源已释放。
- `resume` 必须验证 baseline、change set、contract 和 checkpoint hash。
- ExecutionReceipt 记录实际 flow、tool、版本、参数 hash、ISF job ID 和制品，不允许静默替换。

### 13.6 ISF 资源映射

PACT 的 ResourceLease 是平台预算预留，ISF 的真实队列/license/job 由 ISF 管理。Adapter 必须提供双向映射：

```text
PACT reserve → ISF 可接受的资源请求
ISF queued/running/completed → PACT observation
ISF actual usage → PACT RunSummary
PACT cancel/release → ISF cancel/release + 状态确认
```

平台不得因为本地已有 lease 就假设 ISF 已接受 job，也不得绕过 ISF 直接启动另一个 EDA job 来“加速”。

### 13.7 MockISFAdapter

本地 MockISF 必须模拟：

- 异步提交、排队、heartbeat 和完成；
- Checkpoint callback；
- ArtifactRef 上传/下载语义；
- 重复 callback 和乱序 callback；
- 重复 submit 与 idempotency；
- 队列超时和 license 不足；
- Cancel、pause、resume 和 release；
- 崩溃后的 `TERMINAL_UNKNOWN`；
- 丢失 artifact、hash 不匹配和 execution receipt 不完整；
- 不同 capability 缺失与可诊断错误。

MockISF 不实现任何真实内部 ISF 字段，只验证平台中立契约。

---

## 14. 本地开发、公司集成与交接规范

### 14.1 家庭本地必须完成的交付

本地 M0—M7 完成后，应具备：

```text
完整 Mock 业务闭环
LocalOrchestrator 与 MockISFAdapter
ArtifactResolver 和本地 ArtifactStore
统一 FlowRequest/FlowObservation/ExecutionReceipt
编排契约测试和故障注入
工程师诊断、override、PolicyPack、资源治理
G01—G50 测试
可移植 handoff package
```

本地不得等待真实 ISF 文档才能开发 Core；同样不得为了让 demo 工作而虚构 ISF API。

### 14.2 Handoff Package

交接包只包含允许外出的代码与 synthetic 数据：

```text
源代码与依赖锁文件
SPEC 与 adapter_api_version
配置/schema/fixtures
全部测试与测试基线报告
MockISF 异步 trace
PolicyPack 示例
HandoffManifest
ISFIntegrationChecklist
已知限制和未决映射项
```

`HandoffManifest` 至少包含：

```yaml
handoff_version: "1.0"
spec_version: "2.2"
code_commit_or_hash: "TO_POPULATE"
adapter_api_version: "1.0"
python_version: "3.11+"
dependency_lock_hash: "TO_POPULATE"
test_baseline:
  golden_passed: []
  pytest_command: "python -m pytest"
mock_run_reproduction:
  manifest: "fixtures/design_basic.yaml"
  config: "configs/default_run.yaml"
  seed: 20261224
pending_company_mappings:
  - "ISF authentication and secret reference"
  - "FlowRequest to internal ECO flow mapping"
  - "Checkpoint QoR extraction"
  - "Artifact store and retention mapping"
  - "Resource/license/job cost mapping"
  - "Cancel/resume/reconciliation semantics"
sensitive_data_included: false
```

交接时不得携带真实公司数据。回公司后的数据传输和代码导入必须走公司批准渠道。

### 14.3 公司侧 C0—C6 集成任务卡

以下任务只能在公司批准环境中，由 OpenCode + Kimi3.1 按内部文档执行。

#### C0：ISF 能力与数据口径发现

- 阅读内部 ISF/ECO flow 文档和现有代码；
- 确认认证、job/DAG、队列、callback、artifact、checkpoint、retry/cancel/resume 语义；
- 确认各 EDA tool、版本、license 和资源成本；
- 确认 signoff 指标与 PACT QoRContract 映射；
- 将真实映射写入公司私有 mapping pack。

**DoD：**形成能力矩阵和差异清单；不修改 Core 来迎合私有字段。

#### C1：只读 Artifact 与历史 Trace 接入

- 实现 ISFArtifactStore；
- 将历史内部 ECO run 转为标准 TrialRecord/ResidualRecord；
- 重放真实 trace，校验指标口径和单位；
- 默认不提交新 job。

**DoD：**真实历史 trace 可 replay；敏感数据不进入本地仓库；口径不一致时明确拒绝。

#### C2：ISF Plan-Only 接入

- 实现 ISFOrchestratorAdapter 的 submit/observe/receipt；
- 通过内部 flow 调用真实 PT-DMSA L1/L2；
- 只生成 RepairPlan，不执行 implementation；
- 运行共享编排契约测试。

**DoD：**同一 plan ID 可追踪到 ISF job 和 receipt；重复 submit 不重复运行；核心 Mock 测试保持通过。

#### C3：最小真实 Trial

- 以 `minimal` 资源档位运行一个受控 trial；
- 接通 apply/legalize/route/extract/signoff；
- 获取 action fidelity、checkpoint QoR 和最终 signoff；
- 使用独立 Verifier 和回滚。

**DoD：**一个真实 trial 全链路可追踪；任何失败均可诊断和回滚；无动态补充、无 enforce stopping。

#### C4：Checkpoint、资源与恢复

- 接入 ISF heartbeat、lease、queue、实际资源使用；
- 验证取消、崩溃、未知终态和恢复；
- 接入 disk/license/机器硬边界。

**DoD：**无重复 apply、无孤儿 job、无无限排队；资源估算与实际记录完整。

#### C5：Shadow 闭环与 Rescue

- 运行有限 portfolio；
- 开启 stopping shadow；
- 验证人工 override、PolicyPack 和 warm start；
- 在受控案例中开启一次 rescue。

**DoD：**Shadow 不改变真实 run；rescue 成本可见；所有 override 可审计、可撤销。

#### C6：灰度启用与验收

- 先 replay，再 shadow，再小范围 enforce；
- 与现有内部 ECO flow 做同预算对比；
- 输出 Closure@1、TAT、资源、PPA、误杀和回滚报告；
- 保留一键退回原内部 flow 的能力。

**DoD：**达到公司设定的安全与 QoR 门槛后才扩大流量；不得一次性替换现有生产 flow。

### 14.4 公司侧 OpenCode + Kimi3.1 执行规则

1. 先读取内部 ISF/flow 代码和文档，再实现 mapping，不凭名称猜接口。
2. 每个 C 阶段独立评审和测试，禁止从 C0 直接跳到生产运行。
3. 优先复用本地 Core、schema 和契约测试；ISF 私有逻辑只放公司 adapter/mapping pack。
4. 不在 prompt、日志、support bundle 或外部服务中泄露内部代码、数据和凭据。
5. 真实工具写操作默认需要工程师批准；重试、取消和恢复必须验证幂等性。
6. 每次集成提交同时运行本地 G01—G50 与公司新增集成测试，防止破坏已有能力。

---

## 15. 工程师体验、故障诊断与恢复

### 15.1 设计目标

平台出现问题时，工程师应在一次命令内知道：

```text
发生了什么
影响哪个 run/trial/action/checkpoint
最可能的根因类别
平台已经做了什么保护动作
是否可以安全续跑
下一条建议命令是什么
如何生成脱敏支持包
如何回退到最近可用状态
```

不得只返回堆栈、`failed` 或“模型不准”。

### 15.2 稳定错误码

```text
PACT-CFG：配置、QoRContract、单位或指标口径错误
PACT-CAP：工具版本、license feature 或 adapter 能力缺失
PACT-DATA：baseline、历史数据、脱敏或数据一致性问题
PACT-ADAPTER：工具交互、命令、解析或版本适配问题
PACT-TOOL：外部 EDA 工具运行错误
PACT-RESOURCE：disk/CPU/RAM/license/machine/wall-time 边界
PACT-MODEL：残差、置信度、相似邻居或预测覆盖不足
PACT-STATE：状态机、checkpoint、恢复或并发一致性问题
PACT-VERIFY：最终 signoff、change-set fidelity 或合同验收失败
PACT-UPGRADE：模型、策略、template 或 override 兼容性问题
```

错误码后使用递增编号，例如 `PACT-RESOURCE-003`。错误码及其修复手册必须稳定，不得随重构随意改变。

### 15.3 DiagnosticReport 格式

```yaml
error_code: "PACT-RESOURCE-003"
summary: "Disk guardrail stopped new trials; baseline and incumbent are safe."
run_id: "run_001"
trial_id: "trial_004"
checkpoint: "after_legalization"
evidence:
  disk_used_gb: 0.98
  disk_limit_gb: 1.0
  reclaimable_temp_gb: 0.20
impact:
  current_trial: "paused"
  accepted_incumbent: "unchanged"
recommended_actions:
  - "Inspect reclaimable files with pact-eco gc --dry-run"
  - "Resume with the same budget after cleanup, or explicitly increase max_run_disk_gb"
recovery_command: "pact-eco resume --run runs/run_001"
can_resume: true
owner: "user"
related_events: ["evt_101", "evt_102"]
```

### 15.4 工程师 CLI

```bash
# 环境、配置、license、disk、数据与升级兼容性检查
pact-eco doctor --manifest design.yaml --config run.yaml

# 解释一个 plan/action/verdict，显示证据、风险和副作用
pact-eco explain --run runs/<run_id> --plan <plan_id>
pact-eco explain --run runs/<run_id> --trial <trial_id>

# 对当前或历史故障生成可执行诊断
pact-eco diagnose --run runs/<run_id>
pact-eco diagnose --event <event_id>

# 从安全 checkpoint 恢复；自动先检查孤儿进程、lease 和 disk
pact-eco resume --run runs/<run_id>
pact-eco recover --run runs/<run_id> --mode safe

# 生成默认脱敏、限制大小的支持包
pact-eco support-bundle --run runs/<run_id> --out support.zip

# 查看可回收空间；默认不删除
pact-eco gc --dry-run
pact-eco gc --policy retention.yaml --apply
```

`recover --mode safe` 必须关闭动态补充和 enforce stopping，仅保留 baseline、checkpoint、日志和 Verifier。

### 15.5 崩溃安全与资源回收

所有外部 job 必须记录 `job_id/pid/lease_id/checkpoint/owner/heartbeat`。终止路径包括正常完成、Verifier reject、用户取消、early stop、资源耗尽、异常和进程崩溃。

必须提供：

- `try/finally` 释放本地 lease 和子进程；
- 启动时 reconciliation，识别上次崩溃留下的 job、lock 和临时目录；
- Heartbeat 过期后的安全接管，不得重复释放其他 run 的资源；
- 可幂等执行的 stop/release/cleanup；
- 恢复前验证 checkpoint 完整性和配置 hash；
- 无法安全恢复时保留现场并给出支持包命令，不自动删除证据。

### 15.6 Support Bundle

默认只包含：

```text
脱敏 manifest/config/contract
工具、adapter、模型、policy pack 版本
稳定错误码与关键事件
Checkpoint QoR 摘要和 residual 统计
Action 数量与匿名化 hash
资源使用、lease 生命周期和恢复状态
最小必要 signoff/verification 摘要
```

默认不包含原始 netlist、DEF、SPEF、SDC、完整库文件、客户路径和其他项目数据。支持包必须有大小上限、脱敏报告、内容 manifest 和 checksum。

---

## 16. 人工校正、快速升级与回退

### 16.1 人工校正原则

当方法分析不准时，工程师不应修改源码或直接编辑隐藏数据库。平台必须提供版本化 `EngineerOverride`，用于：

- 修正某个 action/scenario/region 的 residual bias 或 margin；
- 排除一个不可靠 action、candidate、VT/buffer 或区域；
- 调整当前 design 的 warm-start 权重和邻居置信度；
- 批准、拒绝或替换 plan 中的动作；
- 强制继续、暂停、rescue、停止或回滚；
- 将 trial 切回 shadow、plan-only 或保守 baseline；
- 固定或回退模型、策略和 action template 版本。

### 16.2 作用域与优先级

Override 作用域：

```text
action < plan < trial < region < scenario < design < project < global
```

计算优先级：

```text
签核安全和当前 QoRContract 硬约束
> 经批准并版本化的 scoped EngineerOverride
> 当前 design calibration
> 相似邻居 warm start
> global prior
> 内置默认值
```

普通 override 不得放宽 QoRContract。若确需放宽，必须创建新合同版本、明确审批并重新执行完整 signoff，不得在 run 中静默修改。

### 16.3 EngineerOverride 示例

```yaml
schema_version: "2.1"
override_id: "ovr_20261224_001"
author: "engineer_a"
reason: "Current design buffer estimates are consistently optimistic in congested region R7."
evidence: ["trial_002", "trial_003"]
scope:
  type: "region"
  design_id: "block_a"
  region_id: "R7"
  scenarios: ["func_ss"]
effect:
  type: "residual_bias"
  action_types: ["buffer_insertion"]
  setup_optimism_bias_ps: 18.0
  additional_guardband_ps: 10.0
  increase_uncertainty_pct: 25.0
application:
  mode: "new_candidates_and_recheck_active_plan"
  require_l2_recheck: true
  expires_at: "2027-01-24T00:00:00+08:00"
  max_uses: 20
approval:
  status: "approved"
  approver: "lead_b"
rollback:
  previous_override_id: null
```

所有 override 必须保存作者、原因、证据、作用域、生效范围、过期时间、使用次数、审批和回退关系。过期后自动失效，但保留审计记录。

### 16.4 人工校正 CLI

```bash
# 以摘要形式查看候选、预测区间、QoR 副作用和历史证据
pact-eco review --run runs/<run_id> --plan <plan_id>

# 校验 override，不立即生效
pact-eco override check override.yaml

# 先 dry-run，展示影响哪些 trial/action/plan
pact-eco override apply override.yaml --dry-run
pact-eco override apply override.yaml

# 撤销 override，并要求受影响 active plan 重新 L2
pact-eco override revoke ovr_20261224_001

# 将已验证的人工校正沉淀为本地 residual calibration，而不是直接改全局模型
pact-eco calibrate commit --from-override ovr_20261224_001 --scope design
```

交互式 review 可提供 `[a]ccept/[r]eject/[e]dit/[x]explain/[s]top/[q]uit`，同时必须支持脚本化非交互调用。

### 16.5 快速升级单元：Policy Pack

将以下可升级内容从代码中分离：

```text
Action templates
Residual priors 与 guardband 规则
Planner trial templates
Resource profiles
Stopping/rescue thresholds
诊断规则和修复建议
```

每个 `PolicyPack` 必须包含：

```yaml
pack_id: "local-buffer-calibration-v3"
pack_version: "3.0.0"
schema_version: "2.1"
min_platform_version: "2.1.0"
checksum: "SHA256..."
parent_version: "2.0.0"
contents:
  action_templates: "templates.yaml"
  residual_priors: "residuals.yaml"
  stopping_policy: "stopping.yaml"
compatibility:
  contract_schema: "2.0+"
  requires_capabilities: []
rollout:
  mode: "shadow"
  apply_to: "new_trials_only"
  canary_trials: 1
rollback_to: "2.0.0"
```

### 16.6 升级流程

```text
Validate schema/checksum/capability
→ Dry-run compatibility report
→ Shadow 或 canary
→ 比较 Closure、residual、QoR、资源和误杀
→ 用户批准 promote
→ 仅对新 trial 生效
→ 保留上一版本并支持一键 rollback
```

进行中的 trial 默认 pin 旧版本。若必须迁移，需创建新 plan、重新 L2 并记录版本变化；不得在同一 signoff 比较中混用未记录的模型版本。

```bash
pact-eco policy check local-buffer-calibration-v3.yaml
pact-eco policy activate local-buffer-calibration-v3.yaml --mode shadow
pact-eco policy promote local-buffer-calibration-v3 --after-canary
pact-eco policy rollback --to 2.0.0
```

默认禁止联网自动升级。全局代码升级与本地 policy pack 升级分离，常见模型校正无需重新部署平台。

---

## 17. 资源治理实现规范

### 17.1 启动前资源估算

`ResourceEstimator` 在 run 前输出：

```text
预计 trial 数与并行度
DMSA worker 和各类 license/token 峰值
Implementation/extraction/signoff job 峰值
CPU hours、RAM、机器和 wall-time
Baseline 引用、每 trial delta、日志、checkpoint 和历史库 disk
最坏 rescue 追加成本
资源不足时的降级路径
```

真实 run 若存在未填写的硬上限或估算超过上限，默认拒绝启动，并给出可降低成本的明确选项。估算误差本身必须记录，运行中持续更新。

### 17.2 Resource Lease

每类受限资源采用 lease：

```yaml
lease_id: "lease_001"
run_id: "run_001"
trial_id: "trial_002"
resource_type: "implementation_license"
resource_name: "TOOL_FEATURE"
tokens: 1
job_id: "job_123"
state: "active"  # reserved | active | releasing | released | expired
acquired_at: "TIMESTAMP"
heartbeat_at: "TIMESTAMP"
expires_at: "TIMESTAMP"
```

顺序必须为：

```text
Estimate → Validate → Reserve → Acquire lease → Start job → Heartbeat → Stop/job end → Release → Reconcile
```

未获得 lease 不得启动 job。等待 license 的时间计入 wall-time；超过预算则返回 `PACT-RESOURCE`，而不是无限排队。

### 17.3 降级顺序

资源紧张时，只允许按以下顺序降级：

```text
停止启动新 trial
→ 降低并行度
→ 推迟可选的候选搜索/历史训练
→ 尚未进入 implementation 时切为 plan_only
→ 暂停并请求用户决定
```

不得降低最终 L2/signoff 必需口径，不得取消最终 Verifier，不得突破用户动作白名单。

### 17.4 Disk 控制

- Baseline 默认只读引用，不为每个 trial 复制完整 DB；
- Trial 只保存 change set、delta、必要 checkpoint 和日志；
- 若真实工具必须物化完整副本，必须提前计入 disk estimate；
- 历史库、日志和 support bundle 分别有大小上限；
- 成功 trial 的临时 route/extract 文件按 retention policy 回收；
- Baseline、incumbent、Verdict、合同、版本和审计日志默认受保护；
- `gc` 默认 dry-run，删除前列出对象、大小、引用和恢复影响；
- Disk 达限时停止产生新的大文件，并保留恢复所需最小状态。

### 17.5 License 与机器控制

不同工具的 token/job 成本由 adapter capability 提供，平台不得硬编码统一 license 数。用户可分别设置：

```text
max_dmsa_workers
max_implementation_jobs
max_extraction_jobs
max_signoff_jobs
per-tool token caps
max_machine_count / max_cpu_cores / max_ram_gb
```

终态和异常路径必须释放 lease。启动 reconciliation 不得误杀不属于当前 run 的进程。

### 17.6 可观测指标

每次 run 必报：

```text
峰值/平均 disk、CPU、RAM、worker、license、机器数
排队时间、实际运行时间、早停节省时间
每 trial 和 rescue 的增量成本
资源拒绝/降级次数
孤儿 job、过期 lease、回收文件数
估算值与实际值偏差
```

---

## 18. 后续迭代 Backlog（不得阻塞 M0—M6）

### P1：提高 Closure@1

- Repair-plan beam search；
- 非冲突子 plan 重组后重新 L2；
- Scout trial 与信息增益调度；
- 相关残差 block bootstrap 和联合 clean 概率；
- V2 主动预修策略；
- 局部 implementation-in-the-loop。

### P1：降低实现误差

- 更完整 action template 库；
- Spare cell/site/routing track 预留；
- 局部 trial route/RC calibration；
- 空间残差热图；
- 多预测器 disagreement 风险控制；
- 确定性 implementation contract。

### P2：模型与真实 EDA 合作

- 分位数梯度提升树；
- Hierarchical design bias；
- Batch Bayesian optimization；
- Confidence-aware native what-if；
- Implementation-equivalent ECO prediction；
- PrimeTime 原生 QoRContract 与 closure session；
- IREM/IR-drop 跨域副作用。

任何 P1/P2 功能必须继续遵守最终 signoff、checkpoint、回滚和 censored 数据规则。

---

## 19. Kimi Work 首轮启动指令

将下面指令与本 SPEC 一起交给 Kimi Work：

```text
请严格依据 PACT-ECO Kimi Work 开发执行 SPEC v2.2 开始开发。

本轮只完成 M0 和 M1，不要提前实现 M2—M7。
要求：
1. 创建可安装的 Python 仓库和指定目录结构；
2. 实现 Pydantic 数据模型、稳定 seed/ID、weighted quantile、状态机；
3. 实现资源策略、稳定错误码、DiagnosticReport、EngineerOverride、PolicyPack、ArtifactRef、FlowRequest 和 HandoffManifest 的基础 schema；
4. 实现 Mock baseline、action templates、候选生成、shared group 合并、L1/L2、组合 interaction、shadow V1 和 lookahead V2 风险；
5. 实现 plan/explain CLI 与用户动作白名单；
6. 完成 M0/M1 测试及 G01—G07、G15、G22、G35；
7. 不使用真实 PDK、商业 EDA、LLM 或重型 ML 依赖，不写入公司敏感数据、内部 ISF API、凭据或绝对路径；
8. 不读取或向 Planner 暴露 hidden signoff truth；
9. 所有 Mock 输出标记 synthetic=true；
10. 运行 pytest 和 plan/explain CLI，修复失败后再交付；
11. 最终汇报创建的文件、执行的命令、测试结果、已知限制，以及下一轮 M2 的待办。
```

后续每轮使用：

```text
继续 PACT-ECO SPEC v2.2 的下一个未完成里程碑。
先检查上一轮代码和测试，不重构已验收接口，除非新测试证明必须修改。
只实现当前里程碑及其 DoD，运行全量测试后交付。
```

---

## 20. 技术定位

**PACT-ECO 不替代 PrimeTime DMSA 或公司内部 ISF，而在其上增加历史残差迁移、风险自适应组合修复、并行 portfolio、checkpoint 早停与同 trial rescue。家庭本地通过 LocalOrchestrator、MockISF、合成数据和共享契约测试完成 Core；回公司后由 OpenCode + Kimi3.1 仅补充真实 ISF mapping、制品与资源适配，并按 C0—C6 灰度接入内部 ECO flow。工程师可诊断、人工可校正、策略可升级回退、资源可强制限制，以及公司数据不出本地边界，均为一级设计约束。**
