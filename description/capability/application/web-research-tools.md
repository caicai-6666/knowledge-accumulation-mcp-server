# 联网搜索与网页正文读取工具（`search_web` / `view_web_search_results` / `open_web_page`）

本文件描述第 2 梯队网页检索与读取工具组（`search_web`、`view_web_search_results`、`open_web_page`）的业务协同流程、进程内缓存池语义、7 节点网页精炼子图与分页/无正文/图片约束。

---

## 1. 用途与适用范围

- **使用者与目标**：供业务 Agent 从公开网络搜索资料（`search_web`）、分页浏览候选摘要并获取来源标识（`view_web_search_results`），以及抓取并按聚焦需求阅读网页正文与关键配图（`open_web_page`）。
- **明确边界**：
  - 搜索摘要（`search_web` / `view_web_search_results`）不代表已核实网页正文；需要引用具体内容时必须通过 `open_web_page` 抓取正文；
  - 工具结果与提示正文不得作为未核实信息推断依据，未展示图片不能凭图注臆测。

---

## 2. 工具分组契约与缓存池规则

| 工具名 | 单一状态元数据（`meta.progress`） | 核心输入参数（`extra="forbid"`） | 关键缓存与游标语义 |
| --- | --- | --- | --- |
| `search_web` | `online-search` / `正在搜索网页` | `query`（`1..128` 字符，支持 `site:`、`-site:`、`OR`、`-"..."`、`lang:`、`after:`、`before:` 等） | 调用 `WebSearchService` 后写入 `WebSearchPool(capacity=10)`；`count=0` 返回 `empty` 且**不入池、不触发 LRU 淘汰**；字典条目按标准化 URL 去重 |
| `view_web_search_results` | `thinking` / `正在查看搜索结果` | `result_id`、`page`（可选 `StrictInt`） | `page_size=5`；通过 HMAC-SHA256 `SearchPageReference.display_id` 校验与延迟提交（`defer_commit=True`），`invalid_page`/`end_of_results` **不推进默认游标** |
| `open_web_page` | `online-search` / `正在读取网页` | `source_id`、`focus`（首次或缓存淘汰后必填，`1..4000`）、`keywords`（`1..5` 项，仅展示用）、`page`（可选 `StrictInt`） | `WebPageViewer(capacity=10, page_chars=3000)` 缓存键为 `(source_id, focus, scope)`（**排除 `keywords`**）；游标仅在分页构建成功后推进 |

---

## 3. `open_web_page` 7 节点网页精炼子图与关键约束

```mermaid
flowchart LR
    S[START] --> A[fetch_html 抓取网页]
    A --> B[extract_text 提取正文与线索]
    B --> C[load_images SSRF 校验并下载图片]
    C --> D[select_processing 判断原样或精炼]
    D -->|original| E[preserve_original 保留提取原文]
    D -->|refine| F[refine_content MLLM 精炼最多 3 次]
    E --> G[finalize 汇总分页与图片]
    F --> G
    G --> H[END]
```

1. **安全抓取与访问受限降级（`fetch_html` / `extract_text`）**：`fetch_html` 限制 `30s` 超时、最大 `3 MiB` 响应体、最多 `5` 次重定向且 `trust_env=False`；遇到 HTTP `401/403/404/410/451`、非 HTML 或空正文时转入 `no_content` 分支。`extract_text` 使用 `trafilatura`（Markdown 输出、保留链接与表格）提取正文，并扫描访问限制线索与最多 `6` 张候选图片。
2. **图片 SSRF 防护与规格标准化（`load_images`）**：每跳重定向均通过 `public_dns.resolve_public_address` 校验证明非私网/回环/保留地址（含 `198.18.0.0/15` Fake-IP 转 Cloudflare DoH），仅允许 `80/443` 端口；仅接受静态 `JPEG/PNG/WEBP/GIF`、像素 `<= 16 MP`、短边 `>= 48px`，经 EXIF 纠偏与 RGBA 白底转 RGB 后缩放到长边 `<= 1280px`、`<= 4 MiB` PNG 并按 SHA-256 去重。
3. **处理策略路由与纠错轨迹清理（`select_processing` / `refine_content`）**：`select_processing` 仅基于 `focus` 选择 `original` 或 `refine`（异常时回退 `refine`）；`refine_content` 最多尝试 `3` 次调用 `WebMLLMClient` 校验 `WebPageRefinement` 与选中图片索引，并在校验通过后清理失败纠错轨迹，符合 [多轮 Agent 上下文与记忆管理规范](../../standard/agent-context-management.md)。
4. **图片仅在第 1 页附带与连续无正文提示**：`render_web_page_feedback` 仅在 `page == 1` 且存在图片时于 `TextContent` 后附带 `ImageContent`（显式回查 `page=1` 可重看）；同一 URL 连续 `no_content` 达到 `2` 次及以上时追加 `<system-guidence>` 提示换用来源，任一成功读取即重置计数。

---

## 4. 权限、例外与失败处置

- **错误脱敏与映射**：对外统一返回受控错误码，不泄露底层 HTTP 堆栈、密钥或内网探测细节：
  - `search_web`：`invalid_arguments`、`search_failed`；
  - `view_web_search_results`：`invalid_arguments`、`invalid_page`、`end_of_results`、`result_expired`；
  - `open_web_page`：`invalid_arguments`、`invalid_page`、`end_of_results`、`focus_required`、`source_expired`、`source_not_openable`、`session_expired`、`web_page_failed`（以及内部子图归因 `response_too_large`、`http_timeout`、`http_status_error`、`too_many_redirects`、`http_request_failed`、`extraction_failed`、`refinement_request_failed`、`invalid_model_output`、`invalid_processing_result`）。

---

## 5. 依赖、配置与验收关联

- **关联接口与架构**：[MCP Streamable HTTP 统一端点](../../api/mcp-server.md#mcp-streamable-http-统一端点) | [MCP Server 系统架构](../../architecture/system/mcp-server-architecture.md) | [外部服务适配与运行时依赖](../infrastructure/external-services-and-runtime.md)
- **源码实现**：`app/schema/web.py`、`app/service/web_search_service.py`、`app/service/web_page_service.py`、`app/agent/web_page/`、`app/tool/web_search.py`、`app/tool/web_page.py`
- **配置项**：`DEEPSEEK_BASE_URL`、`DEEPSEEK_API_KEY`、`DEEPSEEK_SEARCH_*`、`VLLM_MLLM_*`（见 `.env.example`）
- **自动化验证**：`tests/test_tier2_web.py`、`tests/e2e/test_tier1_features.py`、`tests/e2e/test_tier2_boundaries.py`、`tests/e2e/test_tier3_combinations.py`
