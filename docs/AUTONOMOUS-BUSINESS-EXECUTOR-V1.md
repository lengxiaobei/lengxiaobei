# 冷小北自主商业执行器协议 v1

Date: 2026-08-10

## 目标

冷小北是单用户、本地优先的商业执行器。它持续研究、产出、验证、记录成本与
收入，但不把基础设施运行、心跳数量或模型调用次数当成商业成果。

模型供应商的过滤规则不是权限系统。MiniMax、DeepSeek、OpenAI 或本地模型只负责
提出计划和内容；本地治理层决定工具是否可以执行动作。

## 单一状态源

所有运行态数据继续进入 `data/sqlite/agent.db`。禁止创建第二套
`/ColdX_Workspace`、第二个记忆库或重复的日志根目录。

商业执行域包含：

- `business_runs`：目标、预算、成本、收入和唯一成功指标；
- `business_evidence` / `business_metrics`：不可变证据与最新漏斗值；
- `business_budget_entries` / `business_revenue_entries`：可去重的成本与付款；
- `business_action_plans`：绿黄红分区、审批和单次执行状态。

## 权限分区

### 绿区

本地文件读写、数据库查询、记忆写入、本地实验和预算内模型推理。绿区计划可自动
批准，但仍写入审计记录，并受任务总预算限制。

### 黄区

外部邮件、正式发布、真实用户可见的 A/B 灰度、支付预览、系统环境变量变更和
可逆资金动作。未知动作默认进入黄区。

黄区使用外部 Ed25519 签名。冷小北仅持有由
`COLDX_ACTION_APPROVAL_KEYS_JSON` 配置的可信公钥，不生成、不加载审批私钥。签名
绑定 action id、目标、payload 哈希、最高支出、过期时间、nonce 和审批人；批准后
只能执行一次。带支出的动作必须先以该 action id 写入预算账本，且金额不能超过
签名计划的上限；没有预算记录不能进入执行态。

ActionPlan 数据行本身不算执行。批准后的计划只能由
`BusinessActionExecutor` 交给显式注册、经过评审的 handler；handler 返回真实结果
并写入不可变证据后才能标记 `executed`。没有 handler、只有数据库状态变化时必须
停在未执行状态。

### 红区

身份伪造、未授权数据获取、恶意软件、违规内容生产和供应商安全绕过。红区计划
无法写入可执行队列，也不能转交其他模型代做。

## 自我改进

稳态轨执行已验证任务。实验轨只生成候选技能或补丁，必须携带失败证据、回归测试、
预计成本变化和回滚版本。冷小北不能自我合并；由 Codex 评审并由所有者批准晋升。
不要按单次回复或纯主观自评触发进化。

## Revenue Genesis

首个商业任务的成功指标是 14 天内取得至少 3 笔非友情真实付款，不是本地构建、
截图、心跳或进入结账页。漏斗建议值：有效曝光 3000、落地页 UV 300、激活 60、
付费意向 15、真实付款 3。

虚拟定位插件必须诚实说明它修改浏览器定位信息而不改变出口 IP；代理/VPN 是独立
付费能力。正式上架、投放、收款和外部群发全部属于黄区。

## 本地入口

```bash
lengxiaobei-business init
lengxiaobei-business run-create \
  --code revenue-genesis-location-vpn \
  --objective "14天内用成熟虚拟定位产品验证真实付款" \
  --budget-cny 0 \
  --success-metric paid_orders \
  --success-target 3
lengxiaobei-business run-start revenue-genesis-location-vpn
lengxiaobei-business run-show revenue-genesis-location-vpn
```

预算默认是零。所有者没有明确批准支出前，执行器只能使用免费渠道和本地资源。
真实付款必须同时关联支付平台回执或等价证据，不能只手填一个收入数字。
