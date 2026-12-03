# 受控递归改进（1.34.0）

> 从 SKILL.md 下沉（2026-12-02，aurora-cost-proof-p1 验收第 10 条：SKILL.md ≤500 行）。
> 本节是**操作细节**，判据与边界不变。


运行时可以把阻塞、返工和评审通道故障沉淀为改进候选，但**不能借“改进”之名直接改写上游源码**。候选住 `.aurora/improvements/`，事件账本 append-only 且带 hash-chain 与独立 head 锚；`improve verify` 可重放校验并拒绝截断、缺锚、硬链接与符号链接。

```text
observed → reproduced → proposed → approved → implementing
→ shadow → canary → adopted / rejected / reverted
```

```sh
aurora improve observe   --id imp-001 --payload observe.json
aurora improve reproduce --id imp-001 --actor agent-b --payload reproduce.json
aurora improve propose   --id imp-001 --actor agent-a --payload propose.json
aurora improve approve   --id imp-001 --actor host --payload approve.json
# 仅交互终端：核对候选后输入 APPROVE imp-001，完成宿主签字
aurora improve implement --id imp-001 --actor agent-b --payload implement.json
aurora improve shadow    --id imp-001 --actor agent-b --payload shadow.json
aurora improve canary    --id imp-001 --actor release-bot --payload canary.json
# 仅交互终端：核对金丝雀结果后输入 ADOPT imp-001，完成宿主采纳签字
aurora improve adopt     --id imp-001 --actor host --payload adopt.json
aurora improve list --state canary --json
aurora improve show --id imp-001 --json
aurora improve verify
```

- `approve` 必须显式传 `--actor host`，payload 必须且只能带 `host_signature_ref` 与 `approved_by: host`，并来自交互终端；命令先展示候选与来源指纹，再要求输入 `APPROVE <improvement_id>`。非交互执行、agent 自批或互批均拒绝。
- `adopt` 是第二道宿主门：必须显式传 `--actor host`，payload 带 `result／evidence／host_signature_ref／approved_by: host`，运行时策略可另带 `release_policy_version`，`core_source` 可另带同一 `external_patch_ref`；交互终端输入 `ADOPT <improvement_id>` 才能采纳。已采纳候选只能 `revert`，不能改报 `rejected`。
- `target_layer=runtime_policy／tool_runtime` 只记录运行策略与实现引用；`core_source` 只能记录 `external_patch_ref`，采纳时仍须引用同一补丁，**不写 release policy version、不 apply、不 commit、不 land**。
- 影子／金丝雀报告、样本量、指标与回滚条件先落账，再由人决定采纳；`reject／revert` 保留原因与可选证据。金丝雀 `sample_size` 必须为正整数，`samples` 只能是非空数组／对象且数量与 `sample_size` 一致。
- payload 是严格 JSON 对象：重复键、非有限数、疑似凭据字段（含 cookie／session）或字符串值中的 `JSESSIONID=…`、Bearer／Cookie 头、私钥与 URL 凭据、路径穿越、超过 1 MiB 或非法状态转换都拒绝。
- 交互确认是**流程门**，不是抗同机恶意进程的密码学签名；需要对抗同用户级攻击时，由外部签字器核验 `host_signature_ref`。head 锚用于发现截断／缺锚，不承诺对抗能同时改写账本与锚的同用户攻击者。

**开源边界**：这套机制不必然造成 fork 漂移。发布包仍由上游源码版本决定；用户运行产生的是本地配置、证据与外部补丁引用，不是隐藏的上游分支。只要 core 源码不自动改写、采纳经过 shadow／canary 与人工批准、发布构建可复现，运行时改进就不是源码 fork。
