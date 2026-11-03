from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass

from lightpanda import AsyncCDPServer
from playwright.async_api import async_playwright

BLOCKED_RESOURCES = {
    'font', 'image', 'media', 'beacon', 'object', 'imageset',
    'texttrack', 'websocket', 'csp_report', 'stylesheet',
}


async def close_resource(close, timeout=5):
    """Bound each shutdown step so later resources still get released."""
    try:
        await asyncio.wait_for(close(), timeout)
        return True
    except Exception as exc:
        print(f'    browser cleanup failed: {type(exc).__name__}: {exc}')
        return False


async def finish_startup(start):
    startup = asyncio.create_task(start())
    try:
        return await asyncio.shield(startup)
    except asyncio.CancelledError:
        try:
            await startup
        except Exception:
            pass
        raise


async def enter_resource(stack, resource):
    stack.push_async_callback(close_resource, resource.__aexit__)
    return await finish_startup(resource.__aenter__)


@dataclass
class FetchedPage:
    status: int
    headers: dict[str, str]
    body: bytes
    url: str
    backend: str


class LightpandaSession:
    def __init__(self, timeout: int):
        self.timeout = timeout
        self.stack = None
        self.context = None

    async def close(self):
        stack, self.stack = self.stack, None
        self.context = None
        if stack is not None:
            await stack.aclose()

    async def start(self):
        self.stack = AsyncExitStack()
        try:
            driver = await enter_resource(self.stack, async_playwright())
            server = await enter_resource(self.stack, AsyncCDPServer(
                args=['--http-timeout', str(self.timeout),
                      '--http-connect-timeout', str(self.timeout)],
                env={'LIGHTPANDA_DISABLE_TELEMETRY': 'true',
                     'LIGHTPANDA_DISABLE_CORE_DUMP': '1'},
            ))
            # Playwright uses its Chromium CDP client to connect to Lightpanda;
            # this does not launch a Chromium browser.
            browser = await driver.chromium.connect_over_cdp(
                server.ws_endpoint, timeout=self.timeout,
            )
            self.stack.push_async_callback(close_resource, browser.close)
            self.context = await browser.new_context()
            self.stack.push_async_callback(close_resource, self.context.close)
            await self.context.route('**/*', self.route_request)
        except BaseException:
            await self.close()
            raise

    async def route_request(self, route):
        if route.request.resource_type in BLOCKED_RESOURCES:
            await route.abort()
        else:
            await route.continue_()

    async def fetch(self, url: str) -> FetchedPage:
        if self.context is None:
            await self.start()
        page = await self.context.new_page()
        try:
            response = await page.goto(url, wait_until='load', timeout=self.timeout)
            if response is None:
                raise RuntimeError(f'No navigation response: {url}')
            headers = await response.all_headers()
            is_html = 'html' in headers.get('content-type', '').lower()
            body = b''
            if is_html:
                encoding = await page.evaluate('document.characterSet') or 'utf-8'
                body = (await page.content()).encode(encoding, errors='xmlcharrefreplace')
            return FetchedPage(response.status, headers, body, page.url, 'lightpanda')
        finally:
            if not await close_resource(page.close):
                await self.close()
