"""Playwright browser session & interactive login storage_state manager."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator, Literal, Optional

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

from backend.core.logger import get_logger

logger = get_logger("auth")

AuthMode = Literal["none", "interactive"]


class AuthManager:
    """Manages headless crawling contexts and manual interactive login state persistence.

    Compliance guarantee: Never attempts to solve or bypass CAPTCHAs or anti-bot checks.
    When authentication is required, opens a headed browser for the user to log in once,
    then persists Playwright `storage_state.json` locally for subsequent headless reuse.
    """

    def __init__(
        self,
        site_name: str,
        auth_mode: AuthMode,
        sessions_dir: Path,
        login_url: Optional[str] = None,
        login_required_selector: Optional[str] = None,
        page_timeout_ms: int = 20000,
    ) -> None:
        self.site_name = site_name
        self.auth_mode = auth_mode
        self.sessions_dir = sessions_dir
        self.login_url = login_url
        self.login_required_selector = login_required_selector
        self.page_timeout_ms = page_timeout_ms

    @property
    def state_file(self) -> Path:
        return self.sessions_dir / f"{self.site_name}_state.json"

    async def _is_login_required(self, context: BrowserContext, check_url: str) -> bool:
        if not self.login_required_selector:
            return False
        page = await context.new_page()
        try:
            await page.goto(check_url, wait_until="domcontentloaded", timeout=self.page_timeout_ms)
            locator = page.locator(self.login_required_selector)
            count = await locator.count()
            if count > 0:
                try:
                    return await locator.first.is_visible()
                except Exception:
                    return True
            return False
        finally:
            await page.close()

    async def _perform_interactive_login(self, playwright: Playwright, target_url: str) -> None:
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        browser: Optional[Browser] = None
        context: Optional[BrowserContext] = None
        try:
            logger.info(
                "Launching headed browser for manual login (%s). URL: %s",
                self.site_name,
                target_url,
            )
            browser = await playwright.chromium.launch(headless=False)
            context = await browser.new_context()
            page = await context.new_page()
            await page.goto(target_url, wait_until="domcontentloaded", timeout=self.page_timeout_ms)

            prompt = (
                f"\n[Interactive Auth] Please complete login / verification for '{self.site_name}' "
                "in the browser window, then press Enter here to save session state..."
            )
            await asyncio.to_thread(input, prompt)
            await context.storage_state(path=str(self.state_file))
            logger.info("Saved session storage state to %s", self.state_file)
        finally:
            if context is not None:
                await context.close()
            if browser is not None:
                await browser.close()

    @asynccontextmanager
    async def open_context(self, check_url: Optional[str] = None) -> AsyncIterator[BrowserContext]:
        """Open a Playwright BrowserContext with strict lifecycle cleanup."""
        async with async_playwright() as pw:
            browser: Optional[Browser] = None
            context: Optional[BrowserContext] = None
            try:
                if self.auth_mode == "interactive":
                    login_target = self.login_url or check_url
                    if not self.state_file.is_file():
                        if not login_target:
                            raise ValueError(
                                f"auth_mode='interactive' for '{self.site_name}' requires login_url"
                            )
                        await self._perform_interactive_login(pw, login_target)

                    browser = await pw.chromium.launch(headless=True)
                    context = await browser.new_context(storage_state=str(self.state_file))

                    if login_target and await self._is_login_required(context, check_url or login_target):
                        logger.warning(
                            "Stored session for '%s' appears expired; requesting interactive login.",
                            self.site_name,
                        )
                        await context.close()
                        await browser.close()
                        context = None
                        browser = None
                        await self._perform_interactive_login(pw, login_target)
                        browser = await pw.chromium.launch(headless=True)
                        context = await browser.new_context(storage_state=str(self.state_file))
                else:
                    browser = await pw.chromium.launch(headless=True)
                    context = await browser.new_context()

                yield context
            finally:
                if context is not None:
                    try:
                        await context.close()
                    except Exception:
                        pass
                if browser is not None:
                    try:
                        await browser.close()
                    except Exception:
                        pass
