# 外部专家咨询通用工具（`ask_external_expert` / `continue_external_expert`）

本文件描述第 2 梯队外部专家工具组（`ask_external_expert`、`continue_external_expert`）的提示词共同规则前缀、进程内会话池容量与并发约束、原子提交回滚及错误码契约。

---

## 1. 用途与适用范围

- **使用者与目标**：供业务 Agent 在遇到需要深度推理或结合实时外部检索的疑难问题时，发起多轮独立外部专家咨询（`ask_external_expert` 创建会话，`continue_external_expert` 基于 `session_id` 续聊）。
- **固定共同规则约束**：无论调用方是否在 `ask_external_expert` 中传入自定义 `system_prompt`（仅覆盖专家职责与交付要求），系统提示词**始终保留固定共同规则前缀** `EXPERT_FIXED_CONSTRAINTS`（`# 外部专家共同规则`），确保专家答复边界一致。

---

## 2. 工具参数与提示词编排契约

| 工具名 | 单一状态元数据（`meta.progress`） | 输入参数（`extra="forbid"`） | 系统提示词与渲染规则 |
| --- | --- | --- | --- |
| `ask_external_expert` | `external-expert` / `正在咨询外部专家` | `question`（非空且不能超过 `100_000` 上限字符）、`system_prompt`（可选，覆盖 `# 专家职责与交付要求`） | `EXTERNAL_EXPERT_PROMPT_VERSION="external-expert-v13"`；拼接 `EXPERT_FIXED_CONSTRAINTS` + 职责段落，问题格式化为 `## 求助问题` |
| `continue_external_expert` | `external-expert` / `正在咨询外部专家` | `session_id`（非空）、`question`（非空） | 复用原会话历史（完整保留 `reasoning`、`web_search_call`、`message` 等 `output_items`）后追加新问题 |

- **渲染原则**：成功时 `render_expert_feedback` 原样透传 `render_external_expert_reply` 生成的规范正文（含 `session_id`、当前轮次与适用条件边界，不二次包装 JSON 外壳）；失败时渲染脱敏后的中文原因与处理方向。

---

## 3. 会话池隔离、原子提交与资源释放

```mermaid
flowchart LR
    A[请求进入 ExternalExpertSessionPool] --> B[延迟获取或创建 DeepSeekClient]
    B --> C[同步校验会话/容量并置 entry.busy=True]
    C --> D[调用 DeepSeek Responses API web_search]
    D -->|完成且未超限| E[原子提交新轮次与 output_items]
    D -->|失败/未完成/超限/取消| F[finally 完整回滚且不提交半轮]
```

1. **延迟客户端初始化**：`ExternalExpertSessionPool` 仅在首次咨询时调用 `_get_or_create_client()` 构建 `DeepSeekClient(load_deepseek_settings())`，保证未配置 `DEEPSEEK_API_KEY` 时服务仍可正常启动，并在缺失密钥时于占用或驱逐缓存槽位之前返回 `expert_unavailable`。
2. **会话池上限与忙碌驱逐保护**：默认 `capacity=10`、`max_rounds=20`、`max_history_chars=100_000`；驱逐最久未使用会话时**严格跳过处于 `busy=True` 的在途会话**，全员忙碌则返回 `pool_busy`。
3. **单轮原子回滚**：任一异常（请求失败、未完成响应 `incomplete_response`、轮次或字符上限 `session_limit`、`CancelledError` 或池关闭 `pool_closed`）均在 `finally` 中完整回滚会话状态与 `busy` 标记，不留下半轮历史。
4. **生命周期释放**：通过 `app/tool/registry.py` 登记到 `RegisteredServerResources`，FastAPI `lifespan` 退出时调用 `await expert_pool.aclose()`，关闭池自身延迟创建的 `DeepSeekClient`（不关闭外部测试注入的共享客户端）。

---

## 4. 权限、例外与失败处置

| 错误码 | 触发场景 | 调用方建议动作 |
| --- | --- | --- |
| `pool_closed` | 会话池或服务实例已关闭 | 等待服务重建或重试新实例 |
| `session_expired` | `session_id` 不存在或已被 LRU 淘汰 | 使用 `ask_external_expert` 重新发起咨询 |
| `session_busy` | 同一 `session_id` 存在并发在途请求 | 等待上一轮返回后再续聊 |
| `session_limit` | 超过 `max_rounds=20` 或 `max_history_chars=100_000` | 汇总上下文后新建专家会话 |
| `pool_busy` | 全部会话槽位均在途执行中 | 稍后重试或降低并发咨询数量 |
| `incomplete_response` | 模型响应未完成或缺少可用答复文本 | 稍后重试或调整提问范围 |
| `expert_unavailable` | 未配置 `DEEPSEEK_API_KEY` 或专家配置不可用 | 检查服务环境变量配置 |
| `expert_request_failed` | 上游请求超时、限流或响应异常 | 稍后重试（已脱敏，不含密钥或堆栈） |

---

## 5. 依赖、配置与验收关联

- **关联接口与规范**：[MCP Streamable HTTP 统一端点](../../api/mcp-server.md#mcp-streamable-http-统一端点) | [提示词工程规范](../../standard/prompt-engineering.md) | [外部服务适配与运行时依赖](../infrastructure/external-services-and-runtime.md)
- **源码实现**：`app/schema/external_expert.py`、`app/service/external_expert_service.py`、`app/agent/external_expert/`、`app/tool/external_expert.py`
- **配置项**：`DEEPSEEK_BASE_URL`、`DEEPSEEK_API_KEY`、`DEEPSEEK_MODEL`、`DEEPSEEK_REASONING_EFFORT`、`DEEPSEEK_TIMEOUT_SECONDS`、`DEEPSEEK_MAX_CONCURRENT_REQUESTS`、`DEEPSEEK_MAX_COMPLETION_TOKENS`
- **自动化验证**：`tests/test_tier2_external_expert.py`、`tests/e2e/test_tier1_features.py`、`tests/e2e/test_tier2_boundaries.py`
