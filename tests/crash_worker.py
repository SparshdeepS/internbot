"""Runs one application in its own process and dies without cleanup at a chosen moment. Used by test_pipeline."""

import asyncio
import os
import sys

from internagent.automation import platforms
from internagent.pipeline import control
from internagent.pipeline.worker import WorkerPool

where = sys.argv[1]
real = control.authorize_submit
if where == "before":  # filled, but not authorised
    control.authorize_submit = lambda *a, **k: os._exit(9)
elif where == "between":  # marker written, button not pressed yet

    def authorize(*a, **k):
        real(*a, **k)
        os._exit(9)

    control.authorize_submit = authorize
elif where == "after":  # employer got it, outcome not recorded yet
    platforms.Platform.confirmation = lambda self, url, body, *a: os._exit(9) if "Thank you" in body else None
asyncio.run(asyncio.wait_for(WorkerPool(tick_seconds=0.3, poll_seconds=0.1).run(), 20))
