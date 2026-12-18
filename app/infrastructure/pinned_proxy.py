"""钉钉附件/资源专用代理传输：CONNECT 固定公网 IP，隧道 TLS 仍校验原始域名。"""

from __future__ import annotations

import ipaddress

import httpcore
import httpx
# 与固定 httpx==0.28.1 / httpcore==1.0.9 的流适配保持一致；只复用异常映射，不修改全局 httpcore 行为。
from httpx._transports.default import map_httpcore_exceptions


class _TLSNameStream(httpcore.AsyncNetworkStream):
    """包装代理隧道网络流，在隧道内 TLS 握手时恢复原始目标域名。"""

    def __init__(
        self,
        stream: httpcore.AsyncNetworkStream,
        address: str,
        hostname: str,
        proxy_hostname: str | None = None,
    ) -> None:
        self.stream = stream
        self.address = address
        self.hostname = hostname
        self.proxy_hostname = proxy_hostname

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self.stream.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self.stream.write(buffer, timeout)

    async def aclose(self) -> None:
        await self.stream.aclose()

    def get_extra_info(self, info: str):
        return self.stream.get_extra_info(info)

    async def start_tls(
        self,
        ssl_context,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if self.proxy_hostname is not None:
            # httpcore 也会把请求 SNI 扩展用于 HTTPS 代理首层握手，必须恢复代理自身身份。
            server_hostname = self.proxy_hostname
        else:
            if server_hostname != self.address:
                raise httpcore.ConnectError("附件隧道目标与已校验地址不一致")
            # 只调整目标身份；证书链验证和 check_hostname 保持启用，不改变 CONNECT 地址。
            server_hostname = self.hostname
        stream = await self.stream.start_tls(ssl_context, server_hostname, timeout)
        return _TLSNameStream(stream, self.address, self.hostname)


class _TLSNameBackend(httpcore.AsyncNetworkBackend):
    """自定义异步网络后端，返回支持代理/目标双层 TLS 身份隔离的网络流。"""

    def __init__(self, address: str, hostname: str, proxy_hostname: str | None) -> None:
        self.backend = httpcore.AnyIOBackend()
        self.address = address
        self.hostname = hostname
        self.proxy_hostname = proxy_hostname

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self.backend.connect_tcp(host, port, timeout, local_address, socket_options)
        return _TLSNameStream(stream, self.address, self.hostname, self.proxy_hostname)

    async def sleep(self, seconds: float) -> None:
        await self.backend.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    """将临时代理连接池生命周期绑定到响应流关闭。"""

    def __init__(self, stream, pool: httpcore.AsyncHTTPProxy) -> None:
        self.stream = stream
        self.pool = pool

    async def __aiter__(self):
        with map_httpcore_exceptions():
            async for chunk in self.stream:
                yield chunk

    async def aclose(self) -> None:
        try:
            with map_httpcore_exceptions():
                await self.stream.aclose()
        finally:
            await self.pool.aclose()


class PinnedProxyTransport(httpx.AsyncBaseTransport):
    """专用于固定公网 IP + SNI 原域名的 HTTP/HTTPS 代理传输，禁止同 IP 复用 TLS 身份。"""

    def __init__(self, proxy_url: str) -> None:
        self.proxy = httpx.Proxy(proxy_url)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        hostname = request.extensions.get("sni_hostname")
        # 调用方需先完成域名、协议和公网 DNS 校验；此处再强制约束专用传输输入。
        ip = ipaddress.ip_address(request.url.host)
        if (
            request.url.scheme != "https"
            or request.url.port not in (None, 443)
            or not ip.is_global
            or ip.is_multicast
            or not isinstance(hostname, str)
            or not hostname
        ):
            raise httpx.ConnectError("附件代理请求缺少已校验目标", request=request)

        # 每次下载独立连接池，禁止相同 IP 的不同域名复用前一次的 TLS 身份。
        pool = httpcore.AsyncHTTPProxy(
            proxy_url=str(self.proxy.url),
            proxy_auth=self.proxy.raw_auth,
            proxy_headers=self.proxy.headers.raw,
            ssl_context=httpx.create_ssl_context(verify=True, trust_env=False),
            proxy_ssl_context=(
                httpx.create_ssl_context(verify=True, trust_env=False)
                if self.proxy.url.scheme == "https"
                else None
            ),
            network_backend=_TLSNameBackend(
                str(ip),
                hostname,
                self.proxy.url.host if self.proxy.url.scheme == "https" else None,
            ),
            max_connections=1,
            max_keepalive_connections=0,
        )
        try:
            with map_httpcore_exceptions():
                result = await pool.handle_async_request(
                    httpcore.Request(
                        method=request.method,
                        url=httpcore.URL(
                            scheme=request.url.raw_scheme,
                            host=request.url.raw_host,
                            port=request.url.port,
                            target=request.url.raw_path,
                        ),
                        headers=request.headers.raw,
                        content=request.stream,
                        extensions=request.extensions,
                    )
                )
            return httpx.Response(
                result.status,
                headers=result.headers,
                stream=_ResponseStream(result.stream, pool),
                extensions=result.extensions,
            )
        except BaseException:
            await pool.aclose()
            raise
