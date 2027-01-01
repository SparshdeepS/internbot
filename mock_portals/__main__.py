import uvicorn

from mock_portals.app import app

uvicorn.run(app, host="127.0.0.1", port=8765, log_level="warning")
