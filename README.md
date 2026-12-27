# PACT-ECO — M0—M6 Verified Synthetic Research Workflow

PACT-ECO（Parallel Adaptive Closure for One-Iteration Timing ECO）的本地 Mock 开发仓库。当前实现 SPEC v2.2 的 **M0—M6**：严格数据模型、确定性规划、六类互补 trial、动态 portfolio、checkpoint 化 Mock Implementation、独立 Verifier、incumbent／rollback、恢复 journal、资源 lease、Continue／Rescue／Stop 三态控制、Local／MockISF 共享编排契约、历史残差 Warm Start、工程师校正，以及指标回放、PolicyPack 发布回退、资源回收和安全交接。

> 所有 fixture、执行结果和 signoff 结果均为 `synthetic=true`，不调用真实 EDA、ISF 或商业 license。M1 的 `L2 passed` 只是组合预测；只有 Independent Verifier 可以授权 Trial 进入 `ACCEPTED`。Mock Signoff 本身不设置 verdict。

## 环境与安装

要求 Python ≥3.11。在项目环境安装后运行：

```bash
python -m pip install -e .[dev]
python -m pytest
pact-eco --help
```

运行依赖仅包括 Pydantic v2、PyYAML 和 Typer；开发／测试额外使用 pytest。当前 Mock 流程不需要真实 PDK、商业 EDA、LLM 或重型 ML 库。

## 快速开始

在仓库根目录运行：

```bash
pact-eco doctor --manifest fixtures/design_basic.yaml --adapter mock --config configs/default_run.yaml

pact-eco baseline --manifest fixtures/design_basic.yaml --contract configs/default_contract.yaml

pact-eco plan --manifest fixtures/design_basic.yaml --config configs/default_run.yaml --contract configs/default_contract.yaml --templates configs/trial_templates.yaml

pact-eco portfolio --manifest fixtures/design_basic.yaml --config configs/default_run.yaml --contract configs/default_contract.yaml --templates configs/trial_templates.yaml

pact-eco estimate --manifest fixtures/design_basic.yaml --config configs/default_run.yaml --contract configs/default_contract.yaml

pact-eco run --manifest fixtures/design_basic.yaml --config configs/default_run.yaml --contract configs/default_contract.yaml --templates configs/trial_templates.yaml
```

`plan` 生成一个默认 RepairPlan；`portfolio` 预览默认的三个初始模板，不占用 implementation 资源；`estimate` 在任何执行前校验 CPU、wall-time、RAM、disk、机器、worker、license/token 和 job 峰值。

`run` 默认从 `default + robust + physical_safe` 开始按 slot 分批调度。典型串行 clean fixture 中，`default` 首先成为 incumbent，其余两个未启动模板会被跳过并记录原因。若没有 clean incumbent，则按 `max_new_trials_per_round` 补充 `power_safe`、`hold_safe`、`exploratory`，但绝不超过 `max_trials` 或任何资源硬上限。

显式 `--template` 列表表示用户已明确预算的固定 portfolio，会完整执行，不做默认 portfolio 的动态补充。`--parallel` 启用并行 slot；默认 `parallel_slots=2`，与 `max_parallel_trials=2` 一致。

## 六类 Trial Template

| 模板 | 配置目的 |
|---|---|
| `default` | 默认 target、局部 QoR tolerance 和 DMSA effort |
| `robust` | 更高 setup／hold target、高 effort 和较宽局部预算 |
| `physical_safe` | 禁止 buffer、限制 displacement，优先低物理扰动动作 |
| `power_safe` | 更严格的局部 leakage／total power tolerance |
| `hold_safe` | 更高 hold target 和保护 margin |
| `exploratory` | 可行的替代候选顺序与不同 target 组合 |

配置先做 target／tolerance 联合可行性检查，不独立随机参数。全局硬合同与 trial 局部软目标分开保存：**局部 target／budget miss 会记录在 `soft_budget_violations`，但不会直接判为全局 signoff 失败，也不会自动放宽 QoRContract。**

## 运行、复验与恢复

```bash
pact-eco run --manifest fixtures/design_basic.yaml --stopping-mode shadow

pact-eco verify --run runs/<run_id> --trial <trial_id>

pact-eco rollback --run runs/<run_id> --trial <non_incumbent_trial_id>

pact-eco diagnose --run runs/<run_id>

pact-eco recover --run runs/<run_id> --mode safe

pact-eco resume --run runs/<run_id> --templates configs/trial_templates.yaml
```

- `verify` 独立复算存储的 signoff，不直接修改 Trial 状态。
- `rollback` 只用于非 incumbent，保留 baseline 和审计证据。
- `recover --mode safe` 保留恢复证据；safe resume 禁止动态补充，并从已校验 checkpoint 恢复，不重复已完成的 ECO apply。
- 无 clean incumbent 时，`run` 输出摘要并以退出码 4 结束；未配置真实适配器返回 3。
- `PLAN_ONLY_FALLBACK` 仅在 implementation 资源尚未取得时生效；plan-only 不生成 signoff，不伪装 clean。

## 资源治理

M3 实现了以下顺序的受控生命周期：

```text
Estimate → Validate → Reserve → Acquire lease → Start job
→ Heartbeat → Stop/job end → Release → Reconcile
```

- 默认 Mock run 使用一个共享 synthetic license lease 和一个共享 machine lease；每个活动 trial 另持有一个 slot lease。
- `real_license_count=0`，Mock lease 不代表真实商业 license。
- 正常完成、Verifier reject、工具错误、队列超时和 crash 路径都执行幂等 release／reconciliation。
- Disk 达限时停止新 trial，baseline、incumbent、Verdict、合同、checkpoint 和审计日志受保护，不通过删除证据或放宽合同继续运行。
- MockISF queue 时间计入 wall-time；超时返回稳定 `PACT-RESOURCE` 诊断并释放本地 reservation。
- 降级建议遵循：停止新 trial → 降低并行度 → 推迟可选工作 → 实施前 plan-only → 暂停请求用户决定。

资源与 lease 审计写入 `summary.json`、`metrics.json` 和 `leases.json`。M6 回放会汇总 CPU、wall-time 与 disk 的估算偏差；GC 默认只预览过期临时文件，不触碰恢复证据。

## Checkpoint 早停与 Rescue

每个 checkpoint 在落盘后、下一阶段开始前依次执行确定性 Stop、Rescue 和概率决策：

- 不可恢复的面积、功耗、物理 DRC 或 change-set fidelity 违反会进入 `STOPPED`，释放 job／lease 并保留 checkpoint、rollback 和审计证据；工具 fatal error 仍按 M2 的 `FAILED` 诊断路径处理。
- `stopping_mode=shadow` 只记录 `DistributionEstimate`、`P_valid` 和 Stop 建议，不改变控制流；只有 `enforce` 才执行概率 Stop。无 clean incumbent 时使用更低阈值，避免过早停止。任何模式都不允许跳过最终 signoff 提前接受。
- 无最终 signoff 的 stopped trial 设置 `censored=true`，不产生 Verdict 或真实 residual failure 标签。`execution_receipt.json` 记录未执行阶段的 Saved Compute，run 级汇总写入 `summary.json` 与 `metrics.json`。
- Rescue 只允许配置白名单、全局 repair 白名单和 `allowed_rescue_usage=true` 的高可预测性动作，并受残差覆盖范围、物理 reserve 和最多一次 flow 限制。
- Rescue 的 CPU、wall-time、disk 需求在执行前检查；配置为 0 或需求超过预留额度时不执行。它复用当前 trial 的 slot、machine 和 synthetic license lease，不创建第二个 trial。
- Rescue 成功或失败都记录实际成本；完成额外 flow 后最终 signoff 的 `eco_flow_count=2`。失败仍由 Independent Verifier 判定，崩溃则保留已消耗成本并进入安全恢复路径。

CLI 的 run 输出增加 `saved_compute_cpu_hours`、`eco_flow_count`、`rescue_flow_count`、`stopped_trial_ids` 和 `censored_trial_ids`。

## 物理 DRC 与 IR Drop 风险门

风险适配器在两个位置给出 Continue／Stop／Abstain 建议，不增加新的 Trial 状态：

```text
DMSA_L2 → 候选风险门 → READY_FOR_IMPLEMENTATION → Apply / Legalize / Route
        → after_route 风险门 → Extract → 完整 Signoff → Independent Verifier

Rescue → DMSA_L2 → 重新执行候选风险门
```

- **物理 DRC** 只指 metal short、spacing、via 等物理设计规则问题；max transition、max capacitance、max fanout 仍称为 **timing DRV**，由 PTDMSA 分析和修复，两者不混用标签。
- 风险报告分别包含 `physical_drc`、`static_ir` 和 `dynamic_ir` 的分数、置信度、原因和模型版本。真实动态 IR 适配器应结合 PTDMSA 到达时间窗口；当前 Mock 仅使用公开 synthetic 特征和透明启发式，不是训练后的 AI 模型。
- `risk.mode=shadow` 默认只记录建议；`enforce` 才允许高风险停止；`off` 关闭风险门。任一域置信度低于 `min_confidence` 时报告 Abstain，并继续传统实现与签核流程，不能解释为 clean。
- 候选高风险在远程 implementation submit 前停止，不生成虚假 receipt 或 signoff；布线后高风险在 extraction 前复用 checkpoint 停止、取消和回滚路径。恢复与 rescue 不会绕过相应风险门。
- 无论风险建议是 Continue 还是 Abstain，都不能跳过最终 extraction、物理 DRC、STA／timing DRV、IREM signoff 和 Independent Verifier。

```yaml
risk:
  mode: shadow
  post_route_enabled: true
  stop_threshold: 0.8
  min_confidence: 0.6
  physical_drc_model_version: mock-physical-drc-heuristic-v1
  static_ir_model_version: mock-static-ir-heuristic-v1
  dynamic_ir_model_version: mock-dynamic-ir-heuristic-v1
```

报告写入 `trials/<trial_id>/risk_reports/candidate.json`、`post_route.json`，rescue 另存带 `rescue_<n>` 后缀的报告；`events.jsonl` 同步记录门决策和版本。

## 编排共享契约

```bash
pact-eco orchestrator doctor --backend local
pact-eco orchestrator doctor --backend mock_isf

pact-eco orchestrator contract-test --backend local
pact-eco orchestrator contract-test --backend mock_isf
```

共享契约测试检查幂等 submit、checkpoint observation、执行 receipt、零真实 license、终态和资源释放。测试还覆盖重复／乱序 callback、`TERMINAL_UNKNOWN`、cancel／release reconciliation、ArtifactRef hash 和 backend 切换。

真实 `isf` 仅保留环境中立接口；没有公司批准的认证、流程、制品和资源映射时会明确拒绝，不生成伪调用。

## 历史 Warm Start 与工程师校正

`history.enabled=false` 是默认值，无历史数据库时保持原有规划和执行行为。启用后，只有完成最终 signoff 且未 censored 的 trial 才自动写入 residual；checkpoint 早停样本不会作为完整残差标签。

```yaml
history:
  enabled: true
  backend: jsonl              # 也可使用 sqlite
  store_path: runs/history/residuals.jsonl
  override_dir: runs/overrides
  auto_record: true
```

历史检索会硬过滤指标定义、单位、场景／SI／variation／PBA 签名、工具版本和时间有效性。显式 `design_id=global` 的全局先验与项目邻居分开处理；邻居按设计、violation、物理风险、配置、action mix 和 implementation state 赋权，再依次执行 global → neighbor → current-design 收缩。不相似项目不会被强行迁移，低置信度时保留默认 trial 并扩大预测区间。

```bash
# 查看候选、预测区间、QoR 副作用与历史证据
pact-eco review --run runs/<run_id> --plan <plan_id>

# 校验、预览、应用和撤销人工校正
pact-eco override check override.yaml --override-dir runs/overrides
pact-eco override apply override.yaml --override-dir runs/overrides --dry-run
pact-eco override apply override.yaml --override-dir runs/overrides
pact-eco override revoke <override_id> --override-dir runs/overrides

# 对当前计划应用／撤销时，实际重建候选并重新执行 L2
pact-eco override apply override.yaml --override-dir runs/overrides --run runs/<run_id> --plan <plan_id>

# 将已应用的残差校正沉淀为当前设计的本地校准
pact-eco calibrate commit --from-override <override_id> --scope design --override-dir runs/overrides
```

M5 的 active planning 支持 `residual_bias` 和 `action_mask`。dry-run 不增加 `use_count`；正式 apply／revoke 保留审计；过期或撤销的 override 自动失效。负 residual bias、未经审批的 override 和试图改变决策／硬合同的 effect 会被拒绝。设计级 calibration 不进入其他 design，也不修改全局模型。

## M6 指标回放、策略发布与安全交接

三种回放入口均为只读操作，不提交 job、不修改历史或 run：

```bash
pact-eco replay --history fixtures/history_seed.jsonl --ablation warm-start
pact-eco replay --trace fixtures/mock_isf_trace.jsonl
pact-eco replay --run runs/<run_id> --output replay.json
```

回放汇总 Closure@1、OverallClosure@1、Eligible Coverage、Abstain Rate、Trials-to-Closure、Rollback Rate、残差 MAE／P90／P95、区间覆盖率、Wrong-Continue Cost、Saved Compute、QoR 副作用和资源估算偏差。Closure@1 指首个执行的 trial 被接受；stopped／censored 且没有最终标签的记录不会伪造失败率。历史口径、trace event hash 或 ArtifactRef 大小／SHA-256 不匹配时硬拒绝。

PolicyPack 使用本地不可变文件和内容 checksum，默认禁止联网：

```bash
pact-eco policy check configs/policy_packs/local-buffer-calibration-v3/pack.yaml
pact-eco policy activate configs/policy_packs/local-buffer-calibration-v3/pack.yaml --mode canary --registry runs/policy
pact-eco policy pin --trial <trial_id> --registry runs/policy
pact-eco policy promote local-buffer-calibration-v3 --after-canary --run runs/<run_id> --registry runs/policy
pact-eco policy rollback --to 1.0.0 --registry runs/policy
```

shadow 不改变 active trial；canary 必须记录足够 trial 结果才能 promote；rollback 只影响后续 pin，旧 trial 永远保留原版本。`PolicyPackManager.bind_config()` 供外部 orchestrator 将指定 trial 的版本写入 plan／`model_versions`。**默认 `pact-eco run` 与 `MockRunEngine` 不自动读取注册表，仍使用 `builtin-v1`；灰度调用方必须显式绑定独立 trial／run。**

诊断与安全交接命令：

```bash
pact-eco gc --run runs/<run_id>                         # 默认 dry-run
pact-eco gc --run runs/<run_id> --apply                 # 仅删除明确的过期临时文件
pact-eco support-bundle --run runs/<run_id> --out support.zip
pact-eco handoff export --out handoff-package
```

support bundle 会脱敏、限制大小并生成 manifest，排除 `private`、Mock truth、artifacts 和原始数据库。GC 保护 baseline、incumbent、Verdict、合同、版本、checkpoint、审计及恢复文件。handoff 仅导出白名单源码、测试、配置和 synthetic fixtures，扫描凭据、内部 URL、公司路径与真实设计标识，并保留未脱敏 PolicyPack 的原始字节和内容 hash。新目录中可直接运行测试、Mock run 与共享编排契约。

## M7 公司侧接入准备

`M7_COMPANY_ONBOARDING.md` 提供工具版本、license、指标口径、资源成本、Artifact、进程归属、异常恢复和分阶段验收清单。`configs/isf_mapping.example.yaml` 是全部使用 `UNCONFIGURED` 的 synthetic 示例，不包含真实内部 API 或凭据。

```bash
pact-eco orchestrator mapping-check --mapping configs/isf_mapping.example.yaml
```

只读预检会逐项报告缺失映射。`incomplete` 表示资料不全；`mapping_complete_adapter_pending` 只表示字段完整，仍不代表真实 adapter 已实现。无论配置是否完整，本地预检始终输出 `real_execution_allowed=false`、`real_job_submitted=false` 和 `network_requests=0`。真实私有 mapping pack 应在公司环境单独保存，不进入公开交接包。

## M0—M6 已实现边界

- 严格 Pydantic schema、稳定 SHA-256 ID／seed、确定性 JSONL 和 Trial 状态机。
- 根因候选、共享瓶颈合并、动作白名单、区域排除、L1／L2、shadow V1、lookahead V2 和 plan explain。
- Planner 与 `mock_truth` 隔离；hidden signoff truth 只进入 Mock 执行／Signoff。
- Mock apply／legalize／route／extract、渐进式 checkpoint、action fidelity、故障与崩溃注入。
- 全场景 Mock Signoff、Independent Verifier、incumbent 选择和非破坏性 rollback。
- 六类互补模板、可行性过滤、并行 slot、动态补充、incumbent 后低价值 trial 停止和成本统计。
- ResourceEstimator、资源硬预算拒绝、license／machine／slot lease、heartbeat、释放与 reconciliation。
- 本地原子制品、SHA-256 校验、protected retention、disk 上限和 plan-only 降级。
- Local／MockISF 幂等编排、事件 hash、异常诊断、原子 journal 和无重复 apply 的 resume。
- 确定性 Stop、DistributionEstimate、shadow／enforce 概率建议和无 incumbent 时更保守的阈值。
- 单次白名单 Rescue、追加资源预算、censored 语义、Saved Compute 和同 lease 成本核算。
- DMSA_L2 后与 after_route 的物理 DRC／static IR／dynamic IR 风险门、低置信度 Abstain、shadow／enforce 和可追踪风险产物。
- JSONL／SQLite TrialStore、完整 signoff residual 幂等入库和硬兼容性过滤。
- 加权邻居、current-design shrinkage、Warm Start margin／不确定性及 portfolio 初始排序。
- Scoped EngineerOverride 的审批、TTL、dry-run、apply、revoke、action mask、active plan L2 复核和审计。
- Design-local calibration 隔离，禁止通过 override 放宽硬合同或直接修改全局模型。
- 完整 run／residual／trace 只读回放、历史消融、归一化指标和双后端语义对比。
- 不可变 PolicyPack 的 shadow／canary、结果门禁、promote、rollback、固定 trial pin 和审计。
- 默认 dry-run 的 RetentionGC、脱敏限大小 support bundle、敏感扫描和可复现 handoff package。
- ISF capability 缺失的显式诊断与本地降级建议，不生成伪调用或伪结果。

主要运行产物位于 `runs/<run_id>/`，包括 resolved inputs、plans、checkpoints、risk reports、signoff、execution receipts、可选 `rescue.json`、TrialRecord、`events.jsonl`、`journal.json`、`leases.json`、metrics、summary 和 incumbent。`private/mock_truth.json` 仅供 Mock 执行与恢复使用，不进入 Planner、风险适配器或 checkpoint predictor。

## 当前不包含

**M7 入场清单和只读映射预检已实现，真实工具与公司私有适配尚未实现。** 当前 Warm Start 使用确定性 synthetic residual 统计，物理 DRC／IR 风险门使用确定性 synthetic 启发式，二者都不是经过公司真实数据训练的 AI 模型；真实 EDA／ISF、商业 license、公司流程映射、真实风险模型及资源校准仍需要后续明确配置与验收。M6 验收和 M7 预检仅覆盖本地 synthetic／Mock 研究闭环，不代表真实 signoff、真实风险预测或真实 ISF 已接通。
