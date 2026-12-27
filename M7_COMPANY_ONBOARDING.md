# M7 公司侧 ISF 接入资料与验收清单

本文用于公司环境入场前准备。当前仓库只提供环境中立 schema、示例映射和只读预检；不包含公司内部 API、真实凭据、真实设计标识或真实工具结果。

## 1. 入场前责任人与审批

- [ ] EDA 负责人确认工具版本、流程 owner、signoff owner 和故障升级联系人。
- [ ] ISF 负责人确认 API 文档、测试环境、配额、提交／查询／取消／恢复语义。
- [ ] 安全负责人批准认证方式、secret reference、网络范围、日志与制品脱敏策略。
- [ ] 设计负责人批准测试设计、数据分级、基线使用范围和真实写操作审批人。
- [ ] 资源负责人确认 license、机器、CPU、wall-time、disk 和队列成本归属。
- [ ] 明确首条真实 trial 的审批记录、停止条件、回滚人和现场保留位置。

**禁止把密码、token、密钥或含密钥的 URL 写入 mapping pack。配置文件只保存公司批准的 secret reference。**

## 2. 公司需要提供的资料

### 2.1 工具、流程与版本

- [ ] EDA／ISF／adapter API 的版本、兼容范围和 capability discovery 方式。
- [ ] ECO_APPLY、LEGALIZE、ROUTE、EXTRACT、SIGNOFF 与内部流程阶段的对应关系。
- [ ] 每个阶段的输入、输出、checkpoint、幂等键、尝试次数和终态定义。
- [ ] 工具版本与 parameters hash 的采集位置，以及执行 receipt 的权威来源。

### 2.2 指标与 signoff 口径

- [ ] setup／hold 的场景集合、SI、variation、PBA、单位、corner 和 mode 定义。
- [ ] setup_wns_ps、hold_wns_ps、area_um2、total_power_mw、leakage_power_mw 的来源。
- [ ] new_drc_violations 与 change_set_fidelity_violation 的计算和责任人。
- [ ] 局部 trial 软目标与全局硬 QoRContract 的区分，禁止通过映射放宽合同。
- [ ] 真实 signoff、Independent Verifier 和 baseline／incumbent 的比较口径。
- [ ] 真实数据进入历史残差库前的脱敏、场景签名和工具版本兼容规则。

### 2.3 认证、license 与资源成本

- [ ] secret reference 的签发、轮换、撤销和最小权限范围。
- [ ] license feature、token 数、获取／释放、heartbeat、超时和故障语义。
- [ ] cpu_hours、wall_minutes、disk_gb、real_licenses 的实际采集来源与单位。
- [ ] 队列时间是否计入 wall-time，以及 reservation、lease 和孤儿 job 的归属。
- [ ] 真实资源估算偏差的校准责任和审批边界。

### 2.4 Artifact 与进程归属

- [ ] ArtifactRef 的 backend、locator、size、SHA-256 和不可变存储规则。
- [ ] baseline、incumbent、Verdict、合同、checkpoint、审计和临时文件的所有者。
- [ ] 保留期限、清理权限、GC dry-run 和恢复证据保护规则。
- [ ] 进程、job、callback、artifact 和 resource lease 的对应关系。
- [ ] backend 切换、制品缺失或 hash 不匹配时的拒绝与恢复路径。

### 2.5 异常、取消与恢复

- [ ] 工具异常日志到稳定 PACT 错误码的映射，不在日志中保留敏感原文。
- [ ] timeout、license_unavailable、artifact_integrity、terminal_unknown 的诊断建议。
- [ ] cancel／release 已确认与未确认状态的区别；未知状态不得假设已经释放。
- [ ] resume 的合法 checkpoint、幂等 apply、重复 callback 和乱序事件处理。
- [ ] 安全恢复命令、现场保留位置和 support bundle 的公司安全审批流程。

## 3. 私有映射包接口

以 `configs/isf_mapping.example.yaml` 为字段清单，在公司私有位置另建 mapping pack。不要把真实私有文件复制回公开交接包。

```bash
pact-eco orchestrator mapping-check --mapping configs/isf_mapping.example.yaml
```

示例中的 `UNCONFIGURED` 会被逐项列出。预检输出含义：

- `incomplete`：资料未齐全，只能继续补充映射。
- `mapping_complete_adapter_pending`：字段完整，但真实 adapter 尚未实现和审批。
- `real_execution_allowed=false`：本地预检永不授权真实执行。
- `network_requests=0`、`real_job_submitted=false`：预检本身不联网、不提交 job。

即使字段完整，也必须在公司环境实现适配器、验证 capability、完成安全审批，才能另行开放真实执行。不要用 synthetic Mock 结果填充真实映射或真实执行回执。

## 4. 公司侧分阶段验收

1. **文档审查**：schema、指标、异常、资源、制品与恢复映射全部有 owner 和证据。
2. **离线请求审查**：只生成 FlowRequest，核对 idempotency、stage、合同 hash 和输入引用，不提交。
3. **只读 capability discovery**：验证版本、权限和缺失能力，失败时返回 PACT-CAP-004 和降级建议。
4. **Shadow 单 trial**：经书面批准后执行最小真实 trial；Mock 与真实结果严格分库、分标识。
5. **恢复与故障注入**：验证重复 submit、重复 callback、超时、取消、崩溃和 release 不确定状态。
6. **全量回归**：现有 G01—G50、公司新增集成测试、敏感扫描和独立 signoff 全部通过。
7. **受控 canary**：限定设计、用户、资源和审批范围；旧 trial pin 与 baseline 不可被新版本改写。

## 5. 入场交付物

- 公司私有 mapping pack 及其审查记录，不含明文 secret。
- 真实 adapter API v1.0 实现、capability 报告和稳定错误映射。
- 真实工具版本、license、指标、资源成本、制品与恢复语义证据。
- 单 trial 与故障恢复验收报告，明确真实结果与 synthetic 结果的隔离。
- 脱敏 support bundle、handoff 复现报告和仍未解决的公司映射清单。

## 6. 当前明确边界

本地 M0—M6 与 M7 入场预检不代表真实 ISF 已接通。当前 `ISFOrchestratorAdapter` 仍会拒绝未配置调用；真实工具、真实 license、真实设计 signoff 和公司私有适配必须在公司环境单独实现与验收。
