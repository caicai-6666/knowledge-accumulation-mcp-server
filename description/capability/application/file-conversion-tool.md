# 文档转换与 PDF 无损压缩通用工具（`file_conversion`）

本文件描述第 3 梯队文档转换与 PDF 无损压缩能力——既包含 `app/service/file_conversion/` 对服务端内部开放的转换库，也包含对外暴露的通用 MCP 工具 `file_conversion`。

> **重要边界：** 本轮明确**暂缓实现与暴露任何 PDF 查看工具**（无 `pdf_open`、`pdf_page`、`view_*_file` 或 `PDF_MAX_VISUAL_TOKENS_PER_PAGE`）；`app/service/file_conversion/pdf_open.py` 与 `pdf_lock.py` 仅作为内部原语使用。

---

## 1. 用途与适用范围

- **内部复用能力（`app/service/file_conversion/`）**：向服务端内部模块导出 `ConvertedPDF`、`ConversionError`、`PreparedAttachment`、`convert_image_to_pdf`、`convert_word_to_pdf`、`convert_excel_to_pdf`、`convert_powerpoint_to_pdf`、`compress_pdf_losslessly`、`prepare_attachment`、`prepare_group_attachment`。
- **外部 MCP 工具（`file_conversion`）**：供上游业务应用与 Agent 通过无状态 HTTP `/mcp` 提交 Base64 编码的办公文档、单帧图片或 PDF，完成标准化转 PDF 或 PDF 无损压缩。
- **格式识别原则**：严格基于文件字节内容嗅探真实格式，**绝不轻信调用方传入的 `filename` 扩展名**。

---

## 2. 工具输入、模式路由与输出契约

- **工具注解（MCP `ToolAnnotations`）**：`read_only_hint=True`、`destructive_hint=False`、`idempotent_hint=True`、`open_world_hint=False`。
- **单一状态元数据（MCP `meta`）**：`{"progress": {"type": "thinking", "message": "正在转换或压缩文件"}}`。
- **输入参数（`FileConversionArguments`，`extra="forbid"`）**：
  - `content_base64`（`str`，必填，`min_length=1`）：Base64 编码的输入文件字节；
  - `operation`（`Literal["auto", "to_pdf", "compress_pdf"] = "auto"`）：
    - `auto`：若输入字节以 `%PDF-` 开头（允许去除 UTF-8 BOM/空白/前置 NUL）则校验并执行 `compress_pdf_losslessly`（保留 `password_required`、`no_pages`、`invalid_pdf` 错误语义）；否则按 Excel → PowerPoint → Word → 未识别容器防护 → 单帧图片顺序识别并转 PDF；
    - `to_pdf`：显式拒绝 PDF 输入（`unsupported_format`），仅转换无宏 Word/Excel/PowerPoint 与单帧图片；
    - `compress_pdf`：校验输入为合法且非空页 PDF 后执行无损压缩；
  - `filename`（`str | None = None`）：仅作可读元数据提示，不参与格式判定。
- **输出结构（`FileConversionResult`）**：`status`（`converted_pdf` / `compressed_pdf` / `unchanged_pdf`）、`source_format`、`page_count`、`original_size_bytes`、`output_size_bytes`、`pdf_base64`。
- **多兆载荷支持**：依赖 `MCP_MAX_REQUEST_BODY_BYTES`（默认 `67108864` / `64 MiB`），避免超过 `mcp==2.3.0` 默认 `4 MiB` 限制触发 HTTP `413`。

---

## 3. 转换管线、安全防护与压缩策略

```mermaid
flowchart LR
    A[Base64 解码与空文件校验] --> B{字节内容嗅探}
    B -->|PDF| C[inspect_pdf_openable 校验密码与页数]
    C --> D[compress_pdf_losslessly 无损压缩与签名保护]
    B -->|Office OOXML/OLE| E[锚点/ZIP炸弹/宏/加密校验]
    E --> F[隔离 LibreOffice 2阶段转 PDF + Noto Sans CJK SC]
    B -->|单帧图片| G[40MP/单帧/EXIF/白底合成 + PyMuPDF]
    F --> D
    G --> D
```

1. **Office 安全与结构校验**：
   - OOXML 先校验核心锚点（`word/document.xml`、`xl/workbook.xml`、`ppt/presentation.xml`）及重复压缩条目；
   - 限制 ZIP 条目 `<= 10_000` 且解压后总大小 `<= 256 MiB`（超限返回 `document_too_large`）；
   - 拦截 ZIP 加密位与 OLE `EncryptedPackage`/`EncryptionSummary`（返回 `encrypted_document`）及 `vbaproject.bin`/宏类型（返回 `unsupported_format`）。
2. **两阶段 LibreOffice 与中文字体归一化**：
   - 使用 `BoundedSemaphore(2)` 控制并发，启动前通过 `require_fonts()` 校验 `assets/fonts/NotoSansCJKsc-{Regular,Bold}.otf` 完整存在，并对 ODF 样式应用 `normalize_odf_fonts`；
   - 通过独立隔离的 `UserInstallation` 禁用宏与外部链接，`60s` 超时以 `SIGKILL` 强杀进程组，导出分别启用 `writer_pdf_Export`、`calc_pdf_Export`（`SinglePageSheets=true`、`ExportBookmarks=true`）与 `impress_pdf_Export`（`ExportHiddenSlides=true`），最终剥离敏感元数据并执行无损压缩。
3. **图片与无损压缩约束**：
   - 支持单帧 `JPEG/PNG/WEBP/BMP/GIF/TIFF/HEIF/AVIF`，像素 `<= 40_000_000`，拒绝多帧动图（`multiple_frames`）与高位深/浮点像素模式（`unsupported_pixel_mode`）；
   - 含数字签名（`pdf.get_sigflags() > 0`）或压缩后未减小体积的 PDF 严格原样保留字节并返回 `unchanged_pdf`。

---

## 4. 权限、例外与失败处置

- **脱敏错误码集合**：`empty_file`、`invalid_base64`、`not_pdf`、`password_required`、`no_pages`、`invalid_pdf`、`encrypted_document`、`unsupported_format`、`document_too_large`、`invalid_word`、`invalid_excel`、`invalid_powerpoint`、`multiple_frames`、`too_many_pixels`、`unsupported_pixel_mode`、`invalid_image`、`converter_unavailable`、`font_unavailable`、`converter_busy`、`conversion_timeout`、`output_too_large`、`invalid_output`、`conversion_failed`。

---

## 5. 依赖、配置与验收关联

- **关联接口与环境**：[MCP Streamable HTTP 统一端点](../../api/mcp-server.md#mcp-streamable-http-统一端点) | [外部服务适配与运行时依赖](../infrastructure/external-services-and-runtime.md)
- **源码实现**：`app/schema/file_conversion.py`、`app/service/file_conversion/`、`app/tool/file_conversion.py`
- **配置项**：`OFFICE_CONVERTER_EXECUTABLE`、`MCP_MAX_REQUEST_BODY_BYTES`（见 `.env.example`）
- **自动化验证**：`tests/test_tier3_file_conversion.py`、`tests/e2e/test_tier1_features.py`、`tests/e2e/test_tier2_boundaries.py`
