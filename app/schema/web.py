"""联网搜索与网页正文读取通用工具的 Pydantic v2 DTO 契约。"""

from __future__ import annotations

import base64
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, StrictInt, model_validator

SEARCH_QUERY_DESCRIPTION = (
    "必填，1至128个Unicode字符，不能全为空白。一次聚焦一个检索目标，包含准确对象名称、主题及必要限定；"
    "论文、产品和技术术语优先用已知原名，必要时分别用中英文或别名搜索，不附加答案排版要求。"
    "支持以下DeepSeek检索语法，可用空格组合："
    "site:arxiv.org限定站点；多个备选站点用大写OR连接，如site:arxiv.org OR site:aclanthology.org；"
    '-site:example.com排除站点，-广告排除词，-"release notes"排除完整词组；'
    '英文双引号包住确定的完整词组以精确匹配，如"Attention Is All You Need"；'
    "lang:en限定结果页面为英文，lang:zh,en允许中文或英文，不是指定回答语言；"
    "after:2025-01-01、before:2026-01-01分别限定页面发布日期在该日期之后、之前，也支持YYYY格式，时间区间可组合两者。"
    '例如："Attention Is All You Need" site:arxiv.org lang:en。'
    "仅在确有需要时添加限制；标题不确定时不强加精确词组，日期按实际问题填写。"
    "结果过少时逐步放宽非必要的引号、站点、语言或日期条件，但保留用户明确要求；零结果不能证明资料不存在。"
    "复杂需求拆成多次搜索，每次完整查询（含运算符）都须在128字符内。"
)

RESULT_ID_DESCRIPTION = "search_web返回的完整结果集ID，必须原样复制，不得缩写或猜测。"

SEARCH_PAGE_DESCRIPTION = (
    "从1开始的页码；省略或null首次查看第一页，之后查看下一页。指定非法页或到达末尾不会移动当前位置。"
)

SOURCE_ID_DESCRIPTION = "网页搜索列表返回的完整source_id，原样复制，不能使用行号、结果集ID或自行编写URL代替。"

OPEN_FOCUS_DESCRIPTION = (
    "首次打开或原正文已不可读取时必填，1至4000字符。说明目标对象、阅读范围及必要的处理要求。"
    "普通查询默认保留相关原文及条件，不因中文提问自动翻译，例如“查看主商品的规格和退款限制，排除推荐商品”。"
    "需要全文时明确“保留全部正文、表格、代码、脚注及参考文献，保持原文，不翻译、不概括”；"
    "仅需摘要或翻译时明确范围与语言，例如“用中文概括申请条件，保留所有例外”。"
    "不要加入与阅读无关的指令。后续省略或null沿用该来源最近查看且仍可读取的需求；不同focus会重新读取和处理。"
    "全文原文直接使用提取正文，完整程度仍受来源可读性和正文提取质量限制，不能仅凭成功回执认定无遗漏。"
)

OPEN_KEYWORDS_DESCRIPTION = (
    '供用户查看当前动作的1至5个简短关键词，例如["处理器","内存","价格"]，'
    "从本次关注重点概括，不写完整句子、网址或来源ID。仅用于状态展示，不参与提取或缓存；省略时使用关注重点。"
)

OPEN_PAGE_DESCRIPTION = (
    "从1开始的页码。省略或null时，新结果返回第一页，已读取结果返回下一页；指定页码直接读取该页。末尾或非法页不会移动游标。"
)


class WebToolError(BaseModel):
    """网页搜索与网页读取工具统一失败回执。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    error_code: str = Field(min_length=1, description="失败机器可读错误码，用于程序侧判定失败类型。")
    message: str = Field(min_length=1, description="面向模型或调用方的脱敏失败原因及下一步处理方向。")


class SearchEntry(BaseModel):
    """单条规范化后的网页搜索结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    channel: Literal["general"] = Field(description="网页搜索来源标识，固定 general。")
    rank: StrictInt = Field(ge=1, description="供应商返回的原始名次，从 1 开始。")
    title: str = Field(min_length=1, description="网页标题。")
    content: str = Field(description="网页搜索摘要，不等同于已读取正文。")
    url: HttpUrl = Field(description="可打开的网页来源地址，必须为 HTTP(S) URL。")


class WebSearchResult(BaseModel):
    """外部网页搜索服务的内部结果契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    status: Literal["success", "error"] = Field(description="成功可为空列表；接口失败不能伪装成成功零结果。")
    entries: list[SearchEntry] = Field(default_factory=list, description="按该搜索供应商原始顺序规范化的结果。")
    hint: str | None = Field(default=None, description="失败原因或结果限制说明。")
    error_code: str | None = Field(default=None, description="失败机器码；成功时为空。")

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        if self.status == "error" and (self.entries or not self.hint or not self.error_code):
            raise ValueError("失败搜索必须说明原因，不能携带成功条目")
        if self.status == "success" and self.error_code is not None:
            raise ValueError("成功搜索不能携带错误码")
        return self


class SearchWebArguments(BaseModel):
    """search_web 工具入参校验模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    query: str = Field(min_length=1, max_length=128, description=SEARCH_QUERY_DESCRIPTION)


class ViewWebSearchResultsArguments(BaseModel):
    """view_web_search_results 工具入参校验模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    result_id: str = Field(min_length=1, description=RESULT_ID_DESCRIPTION)
    # 不设置 ge=1，确保 0/-1/99 等越界整数进入池层并产出 invalid_page 而非提前触发 SDK 参数报错
    page: StrictInt | None = Field(default=None, description=SEARCH_PAGE_DESCRIPTION)


class SearchWebData(BaseModel):
    """search_web 成功/空结果结构化输出。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    count: StrictInt = Field(ge=0, description="去重并规范化后的搜索候选总条数。")
    result_id: str | None = Field(default=None, description="搜索结果集唯一标识（格式为 web-search:<uuid>）；零结果时为空。")
    message: str | None = Field(default=None, description="零结果时的提示信息；存在结果时为空。")


class ViewWebSearchResultsData(BaseModel):
    """view_web_search_results 成功结构化输出。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    result_id: str = Field(min_length=1, description="本次查看的搜索结果集唯一标识。")
    page: StrictInt = Field(ge=1, description="本次实际展示的页码，从 1 开始。")
    total_pages: StrictInt = Field(ge=1, description="当前结果集的总页数。")
    count: StrictInt = Field(ge=1, description="当前结果集的候选总条数。")
    content: str = Field(min_length=1, description="当前页渲染后的 Markdown 搜索结果列表正文。")


class WebImage(BaseModel):
    """网页提取并标准化后的内存 PNG 图像对象。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: StrictInt = Field(ge=1, description="本次网页提取结果中的图片编号，从 1 开始。")
    url: str = Field(min_length=1, description="图片的原始公开 HTTP(S) 地址。")
    caption: str = Field(default="", description="图片图注说明。")
    context: str = Field(default="", description="图片邻近正文上下文。")
    width: StrictInt = Field(gt=0, description="标准化后图片宽度（像素）。")
    height: StrictInt = Field(gt=0, description="标准化后图片高度（像素）。")
    # 字节只驻留当前任务；结构化回执、审计和常规序列化均不包含图片内容。
    png: bytes = Field(exclude=True, repr=False, description="标准化后的 PNG 二进制数据，仅在内存保留，不进入序列化回执。")

    def content_block(self) -> dict[str, Any]:
        return {
            "type": "image_url",
            "image_url": {
                "url": "data:image/png;base64," + base64.b64encode(self.png).decode("ascii"),
            },
        }


class OpenWebPageArguments(BaseModel):
    """open_web_page 工具入参校验模型。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    source_id: str = Field(min_length=1, description=SOURCE_ID_DESCRIPTION)
    focus: str | None = Field(default=None, min_length=1, max_length=4000, description=OPEN_FOCUS_DESCRIPTION)
    keywords: list[
        Annotated[str, Field(min_length=1, max_length=24, description="简短状态展示关键词，1 至 24 个字符。")]
    ] = Field(default_factory=list, max_length=5, description=OPEN_KEYWORDS_DESCRIPTION)
    # 不设置 ge=1，确保 0/-1/99 等越界整数进入 WebPageViewer 并产出 invalid_page 而保持游标不变
    page: StrictInt | None = Field(default=None, description=OPEN_PAGE_DESCRIPTION)


class WebPageRequest(BaseModel):
    """首次打开网页子图的输入请求契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    url: HttpUrl = Field(description="外层根据来源标识解析出的 HTTP 或 HTTPS 地址。")
    focus: str = Field(
        min_length=1,
        description="网页阅读需求，说明目标对象、局部或全文范围，以及明确的摘要或翻译要求；默认保留相关原文及原语言。",
    )

    @model_validator(mode="after")
    def no_credentials(self) -> Self:
        if self.url.username or self.url.password:
            raise ValueError("公开网页地址不能包含登录凭据")
        return self


class WebPageResult(BaseModel):
    """首次打开网页子图的输出契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    status: Literal["success", "no_content", "error"] = Field(
        description="success 为有效正文，no_content 为正常读取后未取得可用正文，error 为执行故障。"
    )
    url: str = Field(min_length=1, description="原始请求地址。")
    final_url: str | None = Field(default=None, description="HTTP 重定向后的实际地址，未取得时为空。")
    fetched_at: str | None = Field(default=None, description="抓取时间，带时区的 ISO 8601 字符串，未抓取时为空。")
    content: str | None = Field(default=None, description="仅 status=success 时提供提取原文或精炼正文；无正文及执行失败时为空。")
    images: tuple[WebImage, ...] = Field(
        default=(),
        exclude=True,
        repr=False,
        description="直接保留或精炼选中的真实图片，只在当前任务内存中保留，不进入回执或持久化。",
    )
    hint: str | None = Field(default=None, description="no_content 时必填友好的无正文原因；也用于执行失败或正文不完整等提示。")
    error_code: str | None = Field(default=None, description="仅执行失败时提供机器可读原因；success/no_content 时为空。")
    failed_stage: Literal["fetch_html", "extract_text", "refine_content", "preserve_original", "finalize"] | None = Field(
        default=None,
        description="仅执行失败时提供阶段；success/no_content 时为空。",
    )

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        if self.status == "success":
            if not self.content or self.error_code is not None or self.failed_stage is not None:
                raise ValueError("成功结果必须包含正文且不得包含错误标记")
        elif self.status == "no_content":
            if (
                self.content is not None
                or self.images
                or not self.hint
                or self.error_code is not None
                or self.failed_stage is not None
            ):
                raise ValueError("无正文是正常结果，必须说明原因，不携带正文、图片或错误标记")
        elif self.content is not None or self.images or not self.error_code or not self.hint or not self.failed_stage:
            raise ValueError("失败结果必须包含原因和阶段，且不能返回正文")
        return self


class WebPageRefinement(BaseModel):
    """网页精炼模型 JSON 输出校验契约。"""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    evidence: list[str] = Field(
        description="支持范围判断和内容选择的简短原文依据，不重复整篇正文；无相关依据时可为空列表。"
    )
    reasoning: str = Field(
        min_length=1,
        description="简要说明目标对象、相关性、必要上下文及排除理由；区分噪声、不相关正文和归属不明，不补充外部事实。",
    )
    type: Literal["content", "no_content"] = Field(
        description="content 表示有可归属且与重点相关的有效信息；no_content 表示无可用信息，需要结束本次读取。"
    )
    result: str = Field(
        min_length=1,
        description=(
            "content 时默认保留所需范围的原语言、原句、结构及条件；全文要求覆盖主体正文，明确要求摘要或翻译时才转换。"
            "缺失内容单独说明，不伪称完整；no_content 时为具体友好的无有效信息提示。"
        ),
    )
    selected_images: list[
        Annotated[StrictInt, Field(ge=1, description="本次实际提供的图片编号，从 1 开始。")]
    ] = Field(
        default_factory=list,
        description="保留给主助手查看的图片编号，必须来自本次实际提供的图片；无相关图片或 no_content 时为空列表。",
    )


class WebPagePageOutcome(BaseModel):
    """open_web_page 分页读取成功的结构化结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_id: str = Field(min_length=1, description="本次读取的网页来源标识。")
    focus: str = Field(min_length=1, description="本次读取生效的阅读需求。")
    page: StrictInt = Field(ge=1, description="本次展示的正文页码，从 1 开始。")
    total_pages: StrictInt = Field(ge=1, description="当前缓存结果的总页数。")
    image_count: StrictInt = Field(ge=0, description="当前页附带的图片数量（仅第 1 页附带）。")
    message: str = Field(default="已读取网页内容。", description="面向调用方的读取状态摘要。")
    image_notice: str | None = Field(default=None, description="图片或正文完整性提示说明。")
    content: str = Field(min_length=1, description="当前页的正文文本分片。")
    title: str = Field(default="", exclude=True, description="内部渲染用网页标题。")
    url: str = Field(default="", exclude=True, description="内部渲染用网页地址。")
    fetched_at: str | None = Field(default=None, exclude=True, description="内部渲染用抓取时间。")
    images: tuple[WebImage, ...] = Field(
        default=(),
        exclude=True,
        repr=False,
        description="仅第 1 页用于渲染 ImageContent 的内存图片元组，不进入 structured_content。",
    )


class WebPageNoContentOutcome(BaseModel):
    """open_web_page 无正文正常返回的结构化结果。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["no_content"] = Field(default="no_content", description="无可用正文状态标识。")
    has_content: Literal[False] = Field(default=False, description="明确标识本次未获取到可用正文。")
    source_id: str = Field(min_length=1, description="本次尝试打开的网页来源标识。")
    reason: str = Field(min_length=1, description="无可用正文的简要原因。")
    no_content_count: StrictInt = Field(ge=1, description="同一网页地址连续无正文的累计次数。")
    message: str = Field(min_length=1, description="已分隔的网页读取提示正文。")
    guidance: str | None = Field(
        default=None,
        exclude=True,
        description="连续无正文达到 2 次及以上时附加的操作提示，仅用于可读文本渲染。",
    )


OpenWebPageData = WebPagePageOutcome | WebPageNoContentOutcome | WebToolError
