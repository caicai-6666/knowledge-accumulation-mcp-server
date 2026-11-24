# 当前时间查询通用工具（`get_current_time`）

本文件描述 `知识沉淀MCP Server` 首个跨项目通用工具 `get_current_time` 的业务语义、输出契约、渲染规则与边界约束。

---

## 1. 用途与适用范围

- **使用者与目标**：供各业务应用的 Agent 或 MCP 客户端在需要确认当前日期与时间（如回答“现在几点”、长任务中途核对最新时间）时按需调取。
- **不适用边界**：
  - 本工具仅读取服务端执行时刻的系统时钟，**不证明业务事件真实发生时间**，也**不替换历史任务的时间基准**；
  - 日期加减计算不属于本工具职责（由独立工具承接，见 [精确日历计算通用工具](date-calculator-tool.md)）。

---

## 2. 业务输入与输出契约

- **输入参数**：无参数（以空对象 `{}` 调用）。
- **工具注解（MCP `ToolAnnotations`）**：`read_only_hint=True`、`destructive_hint=False`、`idempotent_hint=False`（每次重新取时）、`open_world_hint=False`。
- **单一状态元数据（MCP `meta`）**：`{"progress": {"type": "thinking", "message": "正在获取当前时间"}}`，供上游业务应用在调用前按需推送至自身 SSE 通道；本服务仅负责单次请求-响应执行，不维护多阶段流式进度。
- **结构化执行结果（`structuredContent`，供程序消费）**：

```json
{
  "current_time": "2026-11-24T11:25:30.123+08:00",
  "timezone": "UTC+08:00",
  "weekday": "星期二"
}
```

- **模型可读正文（`content[0].text`，经独立只读渲染钩子生成）**：

```markdown
### 当前时间

状态：查询成功
当前时间：2026-11-24T11:25:30.123+08:00
时区：北京时间（UTC+08:00）
星期：星期二
```

---

## 3. 执行分层与关键设计决策

```mermaid
flowchart LR
    A[MCP Client / Agent] -->|tools/call get_current_time| B[app/main.py Streamable HTTP]
    B --> C[app/tool/current_time.py]
    C --> D[app/service/time_service.py]
    D -->|CurrentTimeResult| E[render_current_time_feedback]
    E -->|TextContent + structuredContent| A
```

1. **固定东八区时钟基准**：服务层显式使用 `UTC+08:00`（`BEIJING_TIME`），消除容器与宿主机本地时区配置差异带来的时间漂移。
2. **结构化结果与模型正文分离**：遵循 [工具反馈渲染规范](../../standard/tool-feedback.md)，单一时钟读取点生成 `CurrentTimeResult` 后，由独立只读钩子 `render_current_time_feedback` 渲染面向模型的清晰正文，不在渲染期二次取时，也不向模型吐出 JSON 外壳。
3. **启动期 Schema 自检**：工具装配阶段由 `app/tool/schema_guard.py` 校验工具名称唯一性与总体/字段级 `description` 完整性。

---

## 4. 权限、例外与失败处置

- **可见与操作权限**：纯只读无状态通用工具，不涉及用户私有数据或业务库读写。
- **失败边界**：若内部时钟注入（测试场景）返回无时区信息的 naive `datetime`，服务层显式抛出 `ValueError` 拒绝静默假设时区。

---

## 5. 依赖、配置与验收关联

- **关联接口**：[MCP Streamable HTTP 统一端点](../../api/mcp-server.md#mcp-streamable-http-统一端点)
- **源码实现**：`app/schema/time.py`、`app/service/time_service.py`、`app/tool/base.py`、`app/tool/current_time.py`、`app/tool/registry.py`
- **配置项**：依赖基础服务配置 `APP_PORT`、`APP_PATH_PREFIX`、`MCP_MOUNT_PATH`、`MCP_STATELESS_HTTP`（见 `.env.example`）。
- **自动化验证**：`tests/test_current_time_mcp.py` 覆盖 UTC→北京时间转换、无时区拒绝、Schema 自检、统一注册与独立渲染钩子管线（含带参工具 Schema 保留与失败分支分离）、真实 Streamable HTTP 端到端握手/发现/调用、并发调用与未知工具错误边界。
