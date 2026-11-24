# 知识沉淀MCP Server

`knowledge-accumulation-mcp-server` 后端服务，采用**混合模式**架构：封装跨项目高度通用的 MCP 工具供各业务应用按需调取，避免重复开发；强业务耦合或操作应用自有数据库的专用工具由各应用内部自行实现。

> 开发协作规范见 [`AGENTS.md`](AGENTS.md)，详细项目说明与架构设计见 [`description/readme.md`](description/readme.md)。

---

## 已注册通用工具（第 1–3 梯队）

- **第 1 梯队（时间与日历）**：`get_current_time`、`calculate_date`
- **第 2 梯队（联网检索与外部专家）**：`search_web`、`view_web_search_results`、`open_web_page`、`ask_external_expert`、`continue_external_expert`
- **第 3 梯队（文档转换与压缩）**：`file_conversion`（Word / Excel / PPT / 单帧图片转 PDF，以及 PDF 无损压缩）
- **明确暂缓能力**：本轮不注册或暴露任何 PDF 查看工具（如 `pdf_open`、`pdf_page` 等）

---

## 目录结构

```text
knowledge-accumulation-mcp-server/
├── AGENTS.md                 # 项目开发协作规范
├── README.md                 # 仓库快速入口（本文件）
├── .env.example              # 环境变量示例模板（真实凭据放 .env）
├── .gitignore                # 白名单式版本控制规则
├── .dockerignore             # 容器构建上下文忽略规则
├── app/                      # 后端应用核心源码（分层架构：config/router/schema/service/agent/tool/infrastructure）
├── assets/                   # 应用只读静态资源（含 Noto Sans CJK SC 字体及许可证）
├── data/                     # 真实运行数据目录（不入库）
├── tests/                    # 自动化测试、虚构样本与临时产物
├── experiment/               # 实验验证方案、产物与分析日志
└── description/              # 项目权威文档树
```

---

## 本地开发与启动

### 1. 准备环境变量

```bash
cp .env.example .env
# 按本地实际依赖修改 .env 中的外部服务地址、API Key 与 LibreOffice 可执行路径
```

> 若使用 `file_conversion` 转换 Word / Excel / PowerPoint 文档，本机或容器需安装 `LibreOffice`（配置 `OFFICE_CONVERTER_EXECUTABLE`，默认 `soffice`），并保留 `assets/fonts/` 下的 `NotoSansCJKsc-*.otf` 字体资产。

### 2. 安装依赖与启动服务

> 当前运行环境：`Python 3.12` + `FastAPI` + 官方 `mcp==2.3.0`（Streamable HTTP，默认请求体上限 `64 MiB`）+ `LangGraph`。

```bash
# 激活虚拟环境（示例为 conda 环境）
conda activate knowledge-accumulation-mcp-server
pip install -r requirements.txt

# 启动服务（默认监听 127.0.0.1:22100，MCP 端点为 /mcp，健康检查为 /health）
python -m app.main
```

### 3. 运行测试

```bash
# 请在独立测试环境运行，确保测试仅使用 tests/fixtures/ 与 tests/tmp/，不触碰 data/
python -m pytest -v tests/test_registry_and_contracts.py tests/test_current_time_mcp.py
python -m pytest -v --ignore=tests/e2e
python -m pytest -v tests/e2e/test_tier0_contracts.py
```

---

## 文档与规范入口

- [项目总览与边界](description/project.md)
- [项目文档导航](description/readme.md)
- [文档撰写风格手册](description/documentation.md)
- [MCP Server 系统架构](description/architecture/system/mcp-server-architecture.md)
- [API 接口总览](description/api/readme.md)
- [通用验收清单](description/standard/acceptance.md)
- [实验验证规范](description/standard/experiment.md)
- [提示词工程规范](description/standard/prompt-engineering.md)
- [多轮 Agent 上下文与记忆管理规范](description/standard/agent-context-management.md)
- [工具反馈渲染规范](description/standard/tool-feedback.md)
