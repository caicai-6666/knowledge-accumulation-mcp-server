"""首次打开网页的抓取、正文提取、精炼与两条正文路径的统一收束。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from copy import deepcopy
from datetime import datetime, timezone
import ipaddress
import logging
from typing import Any
from urllib.parse import urldefrag, urljoin

import httpx
import lxml.html
from pydantic import ValidationError
import trafilatura

from app.agent.web_page.image import download_images, extract_candidates
from app.agent.web_page.prompt import PROMPT_VERSION, build_refinement_messages
from app.agent.web_page.state import WebPageState
from app.config.mllm import MLLMGenerationSettings, MLLMSettings, load_mllm_settings
from app.infrastructure import public_dns
from app.infrastructure.json_codec import load_model_json, validate_model_payload
from app.infrastructure.web_mllm import WebMLLMClient as MLLMClient
from app.schema.web import WebPageRefinement, WebPageRequest, WebPageResult

logger = logging.getLogger(__name__)


def _error(stage: str, code: str, message: str) -> dict[str, Any]:
    return {"error_code": code, "failed_stage": stage, "hint": message}


def _no_content(message: str) -> dict[str, Any]:
    # 正确识别无正文属于正常业务结果，不能消耗主助手的调用纠错次数。
    return {
        "has_content": False,
        "refined_content": "",
        "selected_images": (),
        "hint": message,
        "error_code": None,
        "failed_stage": None,
    }


def _validate_public_url(value: str, base: str = "") -> httpx.URL:
    url = httpx.URL(urldefrag(urljoin(base, value))[0])
    if (
        url.scheme not in ("http", "https")
        or not url.host
        or url.userinfo
        or url.port not in (None, 80, 443)
    ):
        raise ValueError("网页地址不属于公开 HTTP(S) 页面")
    return url


async def fetch_html(
    state: WebPageState,
    *,
    timeout_seconds: float = 30,
    max_bytes: int = 3 * 1024 * 1024,
    max_redirects: int = 5,
    transport: httpx.AsyncBaseTransport | None = None,
    resolver: Callable[[str, int], Awaitable[str]] | None = None,
) -> dict[str, Any]:
    """流式读取解压后的 HTML；逐跳校验公网 IP 阻断 SSRF，超时覆盖重定向和整个读取过程。"""
    metadata: dict[str, Any] = {}
    active_resolver = resolver or public_dns.resolve_public_address
    addresses: dict[tuple[str, int], str] = {}
    try:
        request = WebPageRequest.model_validate(state["request"])
        metadata["request"] = request
        async with asyncio.timeout(timeout_seconds):
            current = _validate_public_url(str(request.url))
            for hop in range(max_redirects + 1):
                endpoint = (current.host, current.port or (443 if current.scheme == "https" else 80))
                if endpoint not in addresses:
                    addresses[endpoint] = await active_resolver(*endpoint)
                address = addresses[endpoint]
                parsed_ip = ipaddress.ip_address(address)
                if not parsed_ip.is_global or parsed_ip.is_multicast:
                    raise ValueError("网页地址不能指向本地或内网")
                target = current.copy_with(host=address)
                # 每次独立客户端，不携带登录凭据，也不跨网页或跨跳保存 Cookie；连接经校验的公网 IP。
                async with httpx.AsyncClient(
                    timeout=timeout_seconds,
                    follow_redirects=False,
                    transport=transport,
                    trust_env=False,
                ) as client:
                    async with client.stream(
                        "GET",
                        target,
                        headers={"Host": current.netloc.decode(), "Accept": "text/html,application/xhtml+xml"},
                        extensions={"sni_hostname": current.host},
                    ) as response:
                        if response.is_redirect:
                            location = response.headers.get("location", "").strip()
                            if hop >= max_redirects or not location:
                                raise httpx.TooManyRedirects("网页重定向次数过多", request=response.request)
                            current = _validate_public_url(location, str(current))
                            continue
                        metadata.update(
                            final_url=str(current),
                            fetched_at=datetime.now(timezone.utc).isoformat(),
                        )
                        response.raise_for_status()
                        media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                        if media and media not in ("text/html", "application/xhtml+xml"):
                            return {**metadata, **_no_content("链接未返回 HTML 网页，请选择网页正文链接。")}
                        chunks: list[bytes] = []
                        size = 0
                        async for chunk in response.aiter_bytes():
                            size += len(chunk)
                            if size > max_bytes:
                                return {
                                    **metadata,
                                    **_error("fetch_html", "response_too_large", "网页内容超过读取上限，请选择更精简的页面。"),
                                }
                            chunks.append(chunk)
                        html = b"".join(chunks)
                        if not html.strip():
                            return {**metadata, **_no_content("该网页返回了空内容，暂时无法读取正文，请尝试其他来源。")}
                        return {**metadata, "html": html, "error_code": None, "failed_stage": None, "hint": None}
    except (TimeoutError, httpx.TimeoutException):
        return {**metadata, **_error("fetch_html", "http_timeout", "网页读取超时，请稍后重试或选择其他来源。")}
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403, 404, 410, 451):
            message = (
                "该网页需要登录、验证或访问授权，暂时无法读取正文，请尝试其他公开来源。"
                if exc.response.status_code in (401, 403, 451)
                else "该网页已不存在或链接已失效，暂时无法读取正文，请尝试其他来源。"
            )
            return {**metadata, **_no_content(message)}
        return {
            **metadata,
            **_error(
                "fetch_html",
                "http_status_error",
                f"网页服务器返回 HTTP {exc.response.status_code}，未取得正文，请选择其他来源。",
            ),
        }
    except httpx.TooManyRedirects:
        return {**metadata, **_error("fetch_html", "too_many_redirects", "网页重定向次数过多，无法读取正文。")}
    except (ValueError, httpx.InvalidURL):
        return {**metadata, **_error("fetch_html", "unsafe_url", "网页地址不属于受支持的公开 HTTP(S) 页面，无法读取正文。")}
    except (httpx.RequestError, OSError):
        logger.warning("网页 HTTP 读取失败")
        return {**metadata, **_error("fetch_html", "http_request_failed", "网页网络请求失败，请稍后重试或选择其他来源。")}
    return {**metadata, **_error("fetch_html", "too_many_redirects", "网页重定向次数过多，无法读取正文。")}


def _extract(html: bytes, url: str | None, max_images: int) -> tuple[str, str, list[dict[str, str]]]:
    # 保留原始字节，让解析器依据 HTML 编码声明识别中文，避免固定 UTF-8 误解码。
    text = trafilatura.extract(
        html,
        url=url,
        output_format="markdown",
        include_links=True,
        include_tables=True,
        include_comments=False,
    )
    root = lxml.html.fromstring(html)
    for element in root.xpath("//script|//style|//noscript"):
        element.drop_tree()
    visible = " ".join(root.text_content().split())
    # 只保留页面真实出现的限制附近原文；登录入口本身不作为熔断依据。
    clues: list[str] = []
    for marker in ("登录", "登陆", "验证码", "访问受限", "权限", "订阅", "sign in", "log in", "subscribe", "captcha"):
        index = visible.lower().find(marker)
        if index >= 0:
            fragment = visible[max(0, index - 60) : index + 160]
            if fragment not in clues:
                clues.append(fragment)
    return (text or "").strip(), "\n".join(clues), extract_candidates(root, url or "", max_images)


async def extract_text(state: WebPageState, *, max_images: int = 6) -> dict[str, Any]:
    """离线提取正文及访问限制线索；不将非空文本误判为有效业务内容。"""
    if not state.get("html"):
        return _no_content("页面没有可提取的正文，请选择其他来源。")
    try:
        text, access_hint, candidates = await asyncio.to_thread(
            _extract, state["html"], state.get("final_url"), max_images
        )
    except Exception:
        logger.error("网页正文提取失败")
        return _error("extract_text", "extraction_failed", "网页正文解析失败，请选择其他来源。")
    if (not text or not any(char.isalnum() for char in text)) and not candidates:
        return {
            **_no_content("页面没有可提取的正文，可能需要登录或动态加载，请选择其他来源。"),
            "access_hint": access_hint,
        }
    return {
        "extracted_text": text,
        "access_hint": access_hint,
        "image_candidates": candidates,
        "error_code": None,
        "failed_stage": None,
        "hint": None,
    }


async def load_images(
    state: WebPageState,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    max_bytes: int = 4 * 1024 * 1024,
    resolver: Callable[[str, int], Awaitable[str]] | None = None,
) -> dict[str, Any]:
    images, hint = await download_images(
        state.get("image_candidates", ()),
        transport=transport,
        max_bytes=max_bytes,
        resolver=resolver,
    )
    return {"images": images, "image_hint": hint}


async def refine_content(
    state: WebPageState,
    *,
    settings: MLLMSettings | None = None,
    client: Any | None = None,
    audit: list[dict[str, Any]] | None = None,
    max_attempts: int = 3,
    max_images: int = 3,
) -> dict[str, Any]:
    """普通生成后本地验证；纠错只追加最小反馈，原始响应保留在宿主私有审计。"""
    request = WebPageRequest.model_validate(state["request"])
    text = state.get("extracted_text", "")
    images = state.get("images", ())
    if not text.strip() and not images:
        return _no_content("没有可供读取的网页正文，请尝试其他来源。")
    records = audit if audit is not None else []
    # 提取器可能移除导航中的访问限制，独立保留真实原文线索供精炼判断。
    if state.get("access_hint"):
        text += "\n\n页面可见访问提示：\n" + state["access_hint"]
    if state.get("image_hint"):
        text += "\n\n图片读取限制：\n" + state["image_hint"]
    messages = build_refinement_messages(
        text=text, focus=request.focus, images=images, max_images=max_images
    )
    try:
        if settings is None and client is None:
            settings = load_mllm_settings()
        generation = settings.generation if settings is not None else MLLMGenerationSettings()
        async with AsyncExitStack() as stack:
            model = client if client is not None else await stack.enter_async_context(MLLMClient(settings))  # type: ignore[arg-type]
            for attempt in range(1, max_attempts + 1):
                response = await model.create_chat_completion(
                    messages=deepcopy(messages),
                    generation=generation,
                )
                event: dict[str, Any] = {
                    "stage": "refine_content",
                    "prompt_version": PROMPT_VERSION,
                    "attempt": attempt,
                    "response": response.raw_response,
                    "assistant_message": response.assistant_message,
                    "usage": getattr(response, "usage", {}),
                    "finish_reason": response.finish_reason,
                    "accepted": False,
                }
                records.append(event)
                try:
                    if (
                        response.finish_reason != "stop"
                        or response.tool_calls
                        or response.assistant_message.get("refusal")
                    ):
                        raise ValueError("必须正常结束并返回完整 JSON，不能包含工具调用或拒答标记")
                    output = validate_model_payload(WebPageRefinement, load_model_json(response.content))
                    # 编号只能选择实际看过的图；禁止布尔/字符串转换、重复、超量或 no_content 携图。
                    selected = output.selected_images
                    if (
                        any(type(number) is not int for number in selected)
                        or len(selected) != len(set(selected))
                        or len(selected) > max_images
                        or not set(selected) <= {image.number for image in images}
                        or (output.type == "no_content" and selected)
                        or (images and "selected_images" not in output.model_fields_set)
                    ):
                        raise ValueError("图片选择必须使用实际图片编号且符合数量和内容状态")
                except (ValueError, TypeError) as exc:
                    # 不把失败的正文、推断或完整响应反灌到下一轮；私有审计完整保留。
                    event["validation_error"] = str(exc)
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                "上一轮输出未通过本地校验，不能作为结果。请按 Schema 输出完整 JSON，"
                                "字段不得缺失，evidence 为字符串列表，reasoning 和 result 为非空文字，"
                                "type 仅允许 content/no_content；selected_images 只列本次提供的图片整数编号，"
                                "不得重复、虚构或超量；无相关图或 no_content 时为空列表。"
                            ),
                        }
                    )
                    continue
                del messages[2:]
                event.update(
                    accepted=True,
                    message_count_after_cleanup=len(messages),
                    validated_output=output.model_dump(),
                )
                if output.type == "no_content":
                    return _no_content(output.result)
                return {
                    "has_content": True,
                    "refined_content": output.result,
                    "selected_images": tuple(
                        image for number in selected for image in images if image.number == number
                    ),
                    "error_code": None,
                    "failed_stage": None,
                    "hint": None,
                }
    except asyncio.CancelledError:
        records.append({"stage": "refine_content", "status": "cancelled", "error_type": "CancelledError"})
        raise
    except Exception as exc:
        records.append({"stage": "refine_content", "error_type": type(exc).__name__})
        logger.error("网页内容精炼请求失败：error_type=%s", type(exc).__name__)
        return _error("refine_content", "refinement_request_failed", "网页内容精炼服务暂时不可用，请稍后重试。")
    return _error(
        "refine_content",
        "invalid_model_output",
        "网页内容精炼未能生成有效结果，请重试；不能据此判断页面没有有效信息。",
    )


def route_after_stage(state: WebPageState) -> str:
    """执行故障或明确无正文均提前收束，不继续处理不存在的正文。"""
    return "finalize" if state.get("error_code") or state.get("has_content") is False else "continue"


async def finalize(state: WebPageState) -> dict[str, Any]:
    """区分有效正文、正常无正文与执行故障，不泄露处理半成品。"""
    code, stage, hint = state.get("error_code"), state.get("failed_stage"), state.get("hint")
    try:
        request = WebPageRequest.model_validate(state["request"])
        raw_url = str(request.url)
    except ValidationError:
        raw_req = state.get("request")
        raw_url_val = raw_req.get("url") if isinstance(raw_req, dict) else getattr(raw_req, "url", None)
        if isinstance(raw_url_val, str) and raw_url_val.strip():
            try:
                parsed = httpx.URL(raw_url_val.strip())
                raw_url = str(parsed.copy_with(username=None, password=None)) if parsed.userinfo else raw_url_val.strip()
            except Exception:
                raw_url = "invalid-url"
        else:
            raw_url = "invalid-url"
        if not code:
            code, stage, hint = (
                "unsafe_url",
                "finalize",
                "网页地址不属于受支持的公开 HTTP(S) 页面，无法读取正文。",
            )
    content = (state.get("refined_content") or "").strip()
    if not code and state.get("has_content") is False:
        return {
            "result": WebPageResult(
                status="no_content",
                url=raw_url,
                final_url=state.get("final_url"),
                fetched_at=state.get("fetched_at"),
                hint=hint or "本次未取得可用正文，请尝试其他来源，或向用户说明资料限制。",
            )
        }
    if not code and (state.get("has_content") is not True or not content):
        code, stage, hint = (
            "invalid_processing_result",
            "finalize",
            "网页处理结果不完整，请稍后重试或选择其他来源。",
        )
    return {
        "result": WebPageResult(
            status="error" if code else "success",
            url=raw_url,
            final_url=state.get("final_url"),
            fetched_at=state.get("fetched_at"),
            content=None if code else content,
            images=() if code else state.get("selected_images", ()),
            hint=hint if code else (state.get("content_hint") or state.get("image_hint") or None),
            error_code=code,
            failed_stage=stage,  # type: ignore[arg-type]
        )
    }
