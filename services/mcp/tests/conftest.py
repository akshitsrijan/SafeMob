import contextlib
import json
import threading
import time

import pytest
import uvicorn
from mock_backend import MockBackend
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from safemob_mcp.config import Settings

BACKEND_TOKEN = "mock-backend-token-0123456789"
MCP_TOKEN = "mock-client-token-0123456789"


@contextlib.contextmanager
def serve(app):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        assert thread.is_alive() and time.monotonic() < deadline, "test server did not start"
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)


class MockLLM:
    """Speaks the OpenAI-compatible and Anthropic message formats."""

    def __init__(self):
        self.calls = []
        self.status = 200
        self.text = "Mock summary: a high severity pothole."
        self.app = Starlette(routes=[
            Route("/chat/completions", self.openai, methods=["POST"]),
            Route("/v1/messages", self.anthropic, methods=["POST"]),
        ])

    async def openai(self, request):
        self.calls.append(await request.json())
        if self.status != 200:
            return JSONResponse({"error": {"message": "mock limit"}}, self.status)
        return JSONResponse({"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": self.text}}]})

    async def anthropic(self, request):
        self.calls.append(await request.json())
        if self.status != 200:
            return JSONResponse({"type": "error", "error": {"type": "rate_limit_error", "message": "mock limit"}}, self.status)
        return JSONResponse({
            "id": "msg_mock", "type": "message", "role": "assistant", "model": "mock", "stop_reason": "end_turn",
            "stop_sequence": None, "content": [{"type": "text", "text": self.text}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })


@pytest.fixture
def backend():
    mock = MockBackend(BACKEND_TOKEN)
    with serve(mock.app) as url:
        mock.url = url
        yield mock


@pytest.fixture
def llm():
    mock = MockLLM()
    with serve(mock.app) as url:
        mock.url = url
        yield mock


@pytest.fixture
def make_settings(backend):
    def make(**changes):
        return Settings(**{"mcp_token": MCP_TOKEN, "backend_token": BACKEND_TOKEN, "backend_url": backend.url, **changes})

    return make


def prompt_of(call) -> dict:
    return json.loads(call["messages"][-1]["content"])
