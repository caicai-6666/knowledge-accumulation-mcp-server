# 钉钉工作通知通用工具（`send_dingtalk_work_notification`）

本文件描述 `知识沉淀MCP Server` 跨项目通用工具 `send_dingtalk_work_notification` 的业务语义、输入输出契约、独立渲染规则、配置与失败/不确定边界。

---

## 1. 用途与适用范围

- **使用者与目标**：供各业务应用的 Agent 或 MCP 客户端通过钉钉企业内部应用「工作通知」通道，向指定企业员工发送 **Markdown** 格式通知卡片。
- **不适用边界**：
  - 仅支持向精确指定的企业员工 `userid` 列表发送（`1..100` 人，固定 `to_all_user=false`），**不支持**部门 ID 群发（`dept_id_list`）或全员发送；
  - 仅发送 `msgtype="markdown"` 工作通知，不包含 `action_card`、`oa`、机器人单聊或新版互动卡片平台能力；
  - 本工具返回成功仅代表钉钉已受理异步发送任务（返回 `task_id`），**不代表员工已收到或已读**；同员工同内容一天仅送达 1 条。

---

## 2. 业务输入与输出契约

- **输入参数**（严格 `extra="forbid"`，禁止传入未定义字段）：
  - `user_ids`（`list[str]`，必填）：1 到 100 个钉钉企业员工 `userid`；按输入顺序自动去重，禁止空串、空白字符、逗号或控制字符，单项长度 `<= 128`。
  - `app_name`（`str`，必填）：发起本次通知的业务应用名称；去除首尾空白后长度 `1..40`，禁止换行与控制字符。
  - `title`（`str`，必填）：钉钉会话列表、通知栏及卡片顶部展示的单行摘要标题；去除首尾空白后长度 `1..64`，禁止换行与控制字符。
  - `text`（`str`，必填）：工作通知卡片的 Markdown 正文内容；去除首尾空白后长度 `1..4800`。发往钉钉时统一拼装为标题 `【{app_name}】{title}` 与正文模板 `#### {title}\n\n---\n\n{text}\n\n---\n\n> 来源：{app_name}`，确保完整正文不超过钉钉 `5000` 字符上限。
- **工具注解（MCP `ToolAnnotations`）**：`read_only_hint=False`、`destructive_hint=False`、`idempotent_hint=False`、`open_world_hint=True`。
- **单一状态元数据（MCP `meta`）**：`{"progress": {"type": "boardcast", "message": "正在发送钉钉工作通知"}}`。
- **成功结构化结果（`structuredContent`，供程序消费）**：

```json
{
  "status": "submitted",
  "task_id": 256271667526,
  "recipient_count": 2,
  "user_ids": ["zhangsan", "lisi"],
  "app_name": "项目管理平台",
  "title": "项目构建结果通知"
}
```

- **成功模型可读正文（`content[0].text`，经独立只读渲染钩子生成）**：

```markdown
### 钉钉工作通知

状态：已受理（异步发送）
任务 ID：256271667526
来源应用：项目管理平台
接收人数：2
接收员工：zhangsan、lisi
标题：项目构建结果通知
说明：钉钉已受理该异步工作通知任务，不代表员工已收到或已读；同员工同内容一天仅送达 1 条。
```

- **失败或结果不确定结构化结果（`isError=True`）**：

```json
{
  "error_code": "delivery_uncertain",
  "message": "工作通知请求已发出，但因超时、连接中断或服务端异常无法确认钉钉是否已受理。",
  "required_action": "切勿盲目重发，请先在钉钉管理后台或工作通知记录中核对确认未发送后再决定是否重试。",
  "uncertain": true,
  "upstream_code": null
}
```

---

## 3. 执行分层与关键设计决策

```mermaid
flowchart LR
    A[MCP Client / Agent] -->|tools/call send_dingtalk_work_notification| B[app/tool/dingtalk_work_notification.py]
    B -->|校验 SendDingTalkWorkNotificationArguments| C[app/service/dingtalk_work_notification_service.py]
    C -->|call_legacy unwrap_result=False| D[app/infrastructure/dingtalk.py]
    D -->|POST oapi.dingtalk.com/topapi/message/corpconversation/asyncsend_v2| E[DingTalk OpenAPI]
    C -->|ToolOutcome| F[render_dingtalk_work_notification_feedback]
    F -->|TextContent + structuredContent| A
```

1. **按需惰性装配客户端**：服务端启动不强制要求配置钉钉凭据；仅当调用 `send_dingtalk_work_notification` 时才读取配置并校验 `DINGTALK_CORP_ID`、`DINGTALK_APP_KEY`、`DINGTALK_APP_SECRET` 与正整数 `DINGTALK_AGENT_ID`，缺失时返回 `not_configured`，不阻断其他通用工具运行。
2. **明确区分“已明确拒绝”与“结果不确定”**：
   - 发送前参数校验失败、未配置凭据、应用认证失败（401 / 40014 / 42001 / 88）或钉钉明确返回业务错误码时，`uncertain=False`；
   - 发送 POST 请求后遇到超时、连接断开、HTTP `>= 500`、响应损坏或成功响应缺少正整数 `task_id` 时，置为 `delivery_uncertain`（`uncertain=True`），严禁自动重试且提示调用方切勿盲目重发。
3. **协议返回契约兼容**：`asyncsend_v2` 成功响应在顶层返回 `task_id` 而无 `result` 字段，通过 `DingTalkClient.call_legacy(..., unwrap_result=False)` 精确适配。
4. **生命周期自动清理**：`DingTalkWorkNotificationService` 通过 `RegisteredServerResources.dingtalk_notification_service` 绑定到 `MCPServer` 实例，在 FastAPI `lifespan` 关闭时释放自建 `DingTalkClient` 连接与 Token 缓存。

---

## 4. 权限、例外与失败处置

- **错误码清单**：
  - `invalid_arguments`：输入字段缺失、超长、包含额外字段、空白/逗号等；
  - `not_configured`：未配置完整钉钉应用凭据或正整数 `DINGTALK_AGENT_ID`；
  - `auth_unavailable`：企业内部应用认证失败或应用 Token 刷新失败；
  - `upstream_rejected`：钉钉明确拒绝请求（返回 `upstream_code` 数值错误码，不回显上游原始 `errmsg`）；
  - `delivery_uncertain`：已发出请求但因超时/断连/5xx/缺 `task_id` 无法确认是否已受理（`uncertain=True`，禁止自动重发）；
  - `upstream_unavailable`：非发送不确定类网络或代理异常。
- **日志与脱敏**：不记录或回显 `DINGTALK_APP_KEY`、`DINGTALK_APP_SECRET`、`DINGTALK_PROXY_URL`、`access_token` 或上游错误正文。

---

## 5. 依赖、配置与验收关联

- **关联接口与规范**：[MCP Streamable HTTP 统一端点](../../api/mcp-server.md#mcp-streamable-http-统一端点) | [工具反馈渲染规范](../../standard/tool-feedback.md) | [MCP Server 系统架构](../../architecture/system/mcp-server-architecture.md) | [外部服务适配与运行时依赖](../infrastructure/external-services-and-runtime.md)
- **源码实现**：`app/schema/dingtalk_work_notification.py`、`app/service/dingtalk_work_notification_service.py`、`app/tool/dingtalk_work_notification.py`、`app/tool/registry.py`、`app/config/dingtalk.py`、`app/infrastructure/dingtalk.py`
- **配置项**：依赖 `DINGTALK_CORP_ID`、`DINGTALK_APP_KEY`、`DINGTALK_APP_SECRET`、`DINGTALK_AGENT_ID`、`DINGTALK_TIMEOUT_SECONDS`、`DINGTALK_PROXY_URL`（见 `.env.example`）。
- **自动化验证**：`tests/test_dingtalk_work_notification_mcp.py` 覆盖配置校验、精确请求体与 Markdown 渲染正文、`user_ids` 去重与边界拒绝、40014 重试、业务拒绝脱敏、超时/5xx/缺 `task_id` 不确定状态、生命周期关闭清理及真实 Streamable HTTP 端到端调用。
