"""HTML to PDF with the Chromium that Playwright already provides."""

from __future__ import annotations

from playwright.async_api import async_playwright

from internagent.settings import get_settings

_CSS = """
@page { size: Letter; margin: 0.7in 0.75in; }
body { font: 10.5pt/1.4 Georgia, 'Times New Roman', serif; color: #111; }
h1 { font-size: 19pt; margin: 0 0 2pt; } h2 { font-size: 11.5pt; margin: 12pt 0 4pt; border-bottom: 0.6pt solid #555; padding-bottom: 1pt; }
.row { display: flex; justify-content: space-between; gap: 12pt; } .row b { font-weight: 700; } p { margin: 0 0 8pt; }
ul { margin: 2pt 0 6pt; padding-left: 0; list-style: none; } li { margin: 1pt 0; padding-left: 12pt; text-indent: -8pt; } .contact { font-size: 9.5pt; margin-bottom: 4pt; }
.entry { break-inside: avoid; }
"""


async def html_to_pdf(body: str) -> bytes:
    async with async_playwright() as p:
        browser = await p.chromium.launch(chromium_sandbox=get_settings().browser_sandbox)
        try:
            context = await browser.new_context(java_script_enabled=False, offline=True)
            page = await context.new_page()
            await page.set_content(f"<!doctype html><meta charset=utf-8><style>{_CSS}</style><body>{body}</body>")
            return await page.pdf(prefer_css_page_size=True)
        finally:
            await browser.close()
