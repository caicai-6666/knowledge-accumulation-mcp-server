# 外部服务适配与运行时依赖

本文件描述 `知识沉淀MCP Server` 在 `app/infrastructure/`、`app/config/` 与运行时系统层面的共享外部客户端、SSRF 防护、并发限流、字体/LibreOffice 依赖以及完整环境变量契约。

> **安全边界：** 真实 API Key、访问令牌与私有内网模型地址仅允许配置在本机 `.env` 或部署密钥管理中；`.env.example` 与本文档仅保留字段说明、安全默认值或留空占位。

---

## 1. 共享基础设施适配器（`app/infrastructure/`）

| 模块 | 核心职责 | 关键约束与保护机制 |
| --- | --- | --- |
| `deepseek.py` | 封装 DeepSeek Responses API（外部专家多轮调用与内置 `web_search`） | 基于 `openai.AsyncOpenAI`；通过 `model_concurrency` 限流；支持按配置映射推理强度，请求异常脱敏为 `DeepSeekUnavailableError` / `DeepSeekRequestError` |
| `web_mllm.py` | 封装 vLLM OpenAI 兼容 Chat Completions 客户端（供 `open_web_page` 路由与精炼使用） | 结合 `MLLMSettings.thinking_template_kwargs()` 映射模型思考档位（`deepseek-v4.1-flash.txt`、`glm-5.3-flash.txt`、`qwen4.txt`）；单次调用受异步并发限制 |
| `public_dns.py` | 为网页图片下载提供公网 DNS 解析与 SSRF 防护 | 严格拦截私有/回环/保留/多播 IP；当系统 DNS 返回 Fake-IP（`198.18.0.0/15`）时回退至 Cloudflare DoH（`https://1.1.1.1/dns-query`，`trust_env=False`，`5s` 超时，`64 KiB` 上限） |
| `model_concurrency.py` | 提供按事件循环隔离的 `BoundedSemaphore` 并发控制 | 按 `("mllm" \| "embedding" \| "deepseek")` 维度维护限制器；同一事件循环内若并发上限漂移则显式抛出 `RuntimeError` |
| `json_codec.py` | 解析并校验模型返回的 JSON 载荷（`load_model_json` / `validate_model_payload`） | 剥离围栏代码块后解析并通过 Pydantic 严格契约验证，驱动 MLLM 失败重试与纠错 |
| `middleware.py` | 封装 `middleware-service` 平台注册登录与心跳 HTTP 契约 | 不自动重试、不记录凭据正文；校验响应状态 `200`、平台代号一致性与心跳间隔小于有效期 |
| `dingtalk_http.py` | 封装钉钉通用异步 HTTP 客户端（显式代理与日志上下文隔离） | 禁止系统代理与自动重定向、强制 TLS 验证，仅在钉钉请求上下文内屏蔽 `httpx`/`httpcore` 敏感底层日志；代理失败绝不回退直连 |
| `pinned_proxy.py` | 封装钉钉附件/资源下载专用代理传输（`PinnedProxyTransport`） | 仅允许已校验公网非多播 IP 与 HTTPS 443；CONNECT 固定公网 IP 并在隧道内恢复原域名 TLS SNI，锁定 `httpx==0.28.1` / `httpcore==1.0.9` |
| `dingtalk.py` | 封装钉钉企业内部应用 Token 单飞缓存与新旧版 OpenAPI 统一调用基座 | 按需构造、并发合并刷新应用 Token；`call_api`（`/v1.0/*`）与 `call_legacy`（`oapi.dingtalk.com`，支持 `unwrap_result=False` 与发送级 `uncertain` 标记）统一限流读体与 401/40014/42001/88 单次刷新，异常与日志脱敏 |

---

## 2. 系统级运行时依赖（LibreOffice 与字体资产）

- **LibreOffice 可执行程序**：Word（DOCX/DOC）、Excel（XLSX/XLS）与 PowerPoint（PPTX/PPT）转 PDF 依赖系统安装的 LibreOffice，通过 `OFFICE_CONVERTER_EXECUTABLE`（兼容回退 `WORD_CONVERTER_EXECUTABLE`）定位；容器部署填 `soffice`，macOS 本机可填 `/Applications/LibreOffice.app/Contents/MacOS/soffice`。
- **内置中文字体资产**：`assets/fonts/` 随代码库与容器镜像一并分发 `NotoSansCJKsc-Regular.otf`、`NotoSansCJKsc-Bold.otf` 与 `OFL.txt`；转换前通过隔离 `FONTCONFIG_FILE` 注入，保障无中文字体宿主机环境下的排版与缺字兜底。

---

## 3. 环境变量契约（与 `.env.example` 同步）

### 3.1 基础运行与请求体配置（`app/config/server.py`）

| 变量名 | 默认值（`.env.example`） | 说明与校验规则 |
| --- | --- | --- |
| `APP_NAME` | `knowledge-accumulation-mcp-server` | 服务标识，非空字符串 |
| `APP_ENV` | `development` | 运行环境标识 |
| `APP_HOST` | `0.0.0.0` | Uvicorn 监听地址 |
| `APP_PORT` | `22100` | 监听端口，`1..65535` 整数 |
| `APP_PATH_PREFIX` | `""` | 外部网关前缀（非空须以 `/` 开头） |
| `MCP_MOUNT_PATH` | `/mcp` | MCP 挂载子路径（必须以 `/` 开头） |
| `MCP_STATELESS_HTTP` | `true` | 是否启用 Streamable HTTP 无状态模式 |
| `LOG_LEVEL` | `INFO` | 日志级别（`DEBUG/INFO/WARNING/ERROR/CRITICAL`） |
| `MCP_MAX_REQUEST_BODY_BYTES` | `67108864` | Streamable HTTP 单次请求体字节上限（正整数，默认 `64 MiB`，覆盖 SDK 默认 `4 MiB`） |
| `MCP_ALLOWED_HOSTS` | `127.0.0.1:*,localhost:*,[::1]:*,host.docker.internal:*` | DNS Rebinding 防护放行的 Host 白名单（逗号分隔，禁止通配全部 `*`；容器跨服务访问需放行 `host.docker.internal:*` 等调用方 Host） |
| `MCP_ALLOWED_ORIGINS` | `http://127.0.0.1:*,http://localhost:*,http://[::1]:*,http://host.docker.internal:*` | DNS Rebinding 防护放行的 Origin 白名单（逗号分隔，禁止 `*`） |

### 3.2 vLLM MLLM 网页精炼配置（`app/config/mllm.py`）

| 变量名 | `.env.example` 占位/默认值 | 说明 |
| --- | --- | --- |
| `VLLM_MLLM_PROVIDER` / `VLLM_MLLM_ENDPOINT` | `vllm` / `chat_completions` | 模型接入类型与协议端点 |
| `VLLM_MLLM_BASE_URL` / `VLLM_MLLM_API_KEY` | 留空（`""`） | 私有地址与凭据仅填在 `.env`；未配置 `BASE_URL` 时 `load_optional_mllm_settings()` 返回 `None` |
| `VLLM_MLLM_MODEL` / `VLLM_MLLM_TOOL_TAG_FILE` | `qwen38-27b` / `qwen4.txt` | 模型名称与 `assets/tool-tag` 下思考/工具模板文件名（未传环境变量时 `MLLMSettings` 代码缺省兜底为 `qwen3.8-flash-next-nvfp4.txt`） |
| `VLLM_MLLM_TIMEOUT_SECONDS` / `VLLM_MLLM_MAX_CONCURRENT_REQUESTS` | `300` / `20` | 超时秒数与单事件循环并发上限 |
| `VLLM_MLLM_CONTEXT_WINDOW_TOKENS` / `VLLM_MLLM_MAX_COMPLETION_TOKENS` | `262144` / `8192` | 上下文窗口与最大生成长度（须小于窗口） |
| `VLLM_MLLM_TOOL_TAG_ENABLED` / `VLLM_MLLM_ENABLE_THINKING` / `VLLM_MLLM_REASONING_EFFORT` | `true` / `true` / `medium` | 工具标签注入开关、思考模式开关与思考档位（`low/medium/xhigh`） |
| `VLLM_MLLM_TEMPERATURE` / `VLLM_MLLM_TOP_P` / `VLLM_MLLM_TOP_K` / `VLLM_MLLM_MIN_P` / `VLLM_MLLM_PRESENCE_PENALTY` / `VLLM_MLLM_REPETITION_PENALTY` / `VLLM_MLLM_SEED` | `0.7` / `0.8` / `20` / 留空 / `1.5` / `1.0` / `3407` | 采样生成超参数 |

### 3.3 DeepSeek 外部专家与搜索配置（`app/config/deepseek.py`）

| 变量名 | `.env.example` 占位/默认值 | 说明 |
| --- | --- | --- |
| `DEEPSEEK_BASE_URL` / `DEEPSEEK_API_KEY` | `https://api.deepseek.com` / 留空（`""`） | 公共 API 基址与密钥（密钥仅在首次工具调用时必填） |
| `DEEPSEEK_MODEL` / `DEEPSEEK_REASONING_EFFORT` | `deepseek-v4-pro` / `high` | 外部专家模型与思考强度（`none/low/high/max`） |
| `DEEPSEEK_TIMEOUT_SECONDS` / `DEEPSEEK_MAX_CONCURRENT_REQUESTS` / `DEEPSEEK_MAX_COMPLETION_TOKENS` | `300` / `3` / `8192` | 专家请求超时、并发上限与生成上限 |
| `DEEPSEEK_SEARCH_TIMEOUT_SECONDS` / `DEEPSEEK_SEARCH_COUNT` / `DEEPSEEK_SEARCH_TRUST_ENV` | `45` / `10` / `false` | `search_web` 请求超时（`<=300`）、单次召回条数（`1..50`）与代理环境变量开关 |

### 3.4 文档转换配置（`app/config/file_conversion.py`）

| 变量名 | `.env.example` 默认值 | 说明 |
| --- | --- | --- |
| `OFFICE_CONVERTER_EXECUTABLE` | `soffice` | LibreOffice 可执行路径（未设置时兼容读取 `WORD_CONVERTER_EXECUTABLE`） |

### 3.5 中间件平台注册与心跳配置（`app/config/middleware.py`）

| 变量名 | `.env.example` 占位/默认值 | 说明与校验规则 |
| --- | --- | --- |
| `MIDDLEWARE_BASE_URL` | 留空（`""`） | `middleware-service` 无路径/查询/凭据的 HTTP/HTTPS 根地址；与 `MIDDLEWARE_SECRET` 必须同时配置或同时留空（留空则离线运行） |
| `MIDDLEWARE_PLATFORM_CODE` | `mcp-server` | 本服务在中间件注册中心的唯一平台代号，匹配 `^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$` |
| `MIDDLEWARE_SECRET` | 留空（`""`） | 中间件平台认证密钥，仅填在本机 `.env` 或部署密钥中，严禁回显于日志与报错 |
| `MIDDLEWARE_REQUEST_TIMEOUT_SECONDS` | `30` | 单次登录/心跳请求总超时秒数（正数且非 `NaN/Inf`） |
| `MIDDLEWARE_RETRY_INTERVAL_SECONDS` | `30` | 登录或心跳失败后的重试间隔秒数（正数且非 `NaN/Inf`） |

### 3.6 钉钉核心连接与固定出口代理配置（`app/config/dingtalk.py`、`app/config/dingtalk_proxy.py`）

| 变量名 | `.env.example` 占位/默认值 | 说明与校验规则 |
| --- | --- | --- |
| `DINGTALK_CORP_ID` | 留空（`""`） | 企业内部应用 CorpId（构造 `DingTalkClient` 时强制非空且无空白；全空时不影响服务启动） |
| `DINGTALK_APP_KEY` | 留空（`""`） | 钉钉应用 AppKey（`SecretStr` 保存且排除序列化，严禁回显于日志与报错） |
| `DINGTALK_APP_SECRET` | 留空（`""`） | 钉钉应用 AppSecret（`SecretStr` 保存且排除序列化，严禁回显于日志与报错） |
| `DINGTALK_AGENT_ID` | 留空（`""`） | 企业内部微应用数字 AgentID（调用 `send_dingtalk_work_notification` 发送工作通知时强制为正整数；留空不影响服务启动） |
| `DINGTALK_TIMEOUT_SECONDS` | `10` | 钉钉 API 请求、Token 获取与下载单次超时秒数（正数且非 `NaN/Inf`） |
| `DINGTALK_PROXY_URL` | 留空（`""`） | 可选 HTTP/HTTPS 固定出口代理根地址（`SecretStr`；禁止路径、查询、片段与控制字符；留空直连，配置后不读系统代理且失败不回退直连） |

---

## 4. 关联文档

- [MCP Server 系统架构](../../architecture/system/mcp-server-architecture.md)
- [联网搜索与网页正文读取工具](../application/web-research-tools.md) | [外部专家咨询通用工具](../application/external-expert-tools.md) | [文档转换与 PDF 无损压缩通用工具](../application/file-conversion-tool.md) | [钉钉工作通知通用工具](../application/dingtalk-work-notification-tool.md)
