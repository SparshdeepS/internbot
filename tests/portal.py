"""Shared helpers for tests that drive a real browser against the mock portals."""

from __future__ import annotations

import socket
import threading
import time
from contextlib import asynccontextmanager

import httpx
import uvicorn
from mock_portals.app import app
from playwright.async_api import async_playwright

from internagent.answers.resolver import Context, Resolver
from internagent.automation.forms import Upload
from internagent.automation.runner import Plan, Runner

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"


class Portal:
    def __init__(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        threading.Thread(target=self._server.run, daemon=True).start()
        for _ in range(100):
            if self._server.started:
                break
            time.sleep(0.05)
        httpx.post(self.url + "/_reset")

    @property
    def submissions(self):
        return httpx.get(self.url + "/_submissions").json()

    def stop(self):
        self._server.should_exit = True


class RecordingHooks:
    def __init__(self):
        self.marker, self.cleared, self.events, self.accounts, self.block = 0, 0, [], {}, None

    def check_alive(self): ...
    def authorize_submit(self, url):
        if self.block:
            raise self.block
        self.marker += 1

    def clear_submit_marker(self):
        self.cleared += 1

    def checkpoint(self, data):
        self.last_checkpoint = data

    def event(self, message, screenshot=None, level="info"):
        self.events.append(message)

    def get_account(self, host):
        return self.accounts.get(host)

    def save_account(self, host, username, password):
        self.accounts[host] = {"username": username, "password": password}

    def save_session(self, host, state):
        self.accounts[host]["storage_state"] = state


@asynccontextmanager
async def chromium():
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            yield browser
        finally:
            await browser.close()


async def drive(
    url, profile, *, mode="submit", approved=None, ai=None, hooks=None, company="Medlane", browser=None, **plan
):
    hooks = hooks or RecordingHooks()
    resolver = Resolver(
        profile,
        approved or {},
        Context(company, "Software Engineering Intern", "Python backend work", ["Austin, TX"]),
        ai,
    )
    args = {
        "resume": Upload("resume.pdf", "application/pdf", PDF),
        "cover_letter": None,
        "review_generated": False,
    } | plan
    spec = Plan(url=url, mode=mode, profile=profile, resolver=resolver, **args)
    if browser:
        return await Runner(browser, spec, hooks).run(), hooks
    async with chromium() as b:
        return await Runner(b, spec, hooks).run(), hooks
