"""Tests for the LLM client (rate limits, retries, token counting) using a FAKE network.

Run from the project root:  python -m tests.test_llm
"""
import io
import json
import urllib.error
import urllib.request
from email.message import Message

from app import llm

SLEEPS = []
HEADERS = []
llm.time.sleep = lambda s: SLEEPS.append(s)       # do not really wait during tests


class FakeResponse:
    def __init__(self, data):
        self.data = json.dumps(data).encode()

    def read(self):
        return self.data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def ok_reply(text="hello"):
    return {"choices": [{"message": {"content": text, "tool_calls": [
        {"id": "c1", "type": "function", "function": {"name": "view_cart", "arguments": "{}"}}]}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20}}


def http_error(code, body="", retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["retry-after"] = str(retry_after)
    return urllib.error.HTTPError("http://x", code, "err", headers, io.BytesIO(body.encode()))


def install(steps):
    """steps: list of replies or exceptions, used one per network call."""
    sent = []

    def fake_urlopen(request, timeout=0):
        HEADERS.append(request)
        sent.append(json.loads(request.data))
        step = steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return FakeResponse(step)

    urllib.request.urlopen = fake_urlopen
    return sent


def client(model="llama-3.3-70b-versatile"):
    return llm.LLMClient(api_key="k", base_url="http://x", model=model)


def test_success_parses_tool_calls_and_counts_tokens():
    install([ok_reply()])
    c = client()
    reply = c.complete([{"role": "user", "content": "hi"}], [])
    assert reply["tool_calls"][0]["name"] == "view_cart" and reply["tool_calls"][0]["arguments"] == {}
    assert c.usage == {"calls": 1, "prompt_tokens": 100, "completion_tokens": 20}


def test_rate_limit_waits_then_retries():
    SLEEPS.clear()
    install([http_error(429, "slow down", retry_after=3), ok_reply()])
    reply = client().complete([], [])
    assert reply["content"] == "hello" and SLEEPS and 3 <= SLEEPS[0] <= 4


def test_rate_limit_wait_is_read_from_the_message_too():
    assert llm._wait_seconds(http_error(429, "Please try again in 7.2s."), "Please try again in 7.2s.") == 7.2
    assert llm._wait_seconds(http_error(429, ""), "try again in 500ms") == 0.5
    assert llm._wait_seconds(http_error(429, ""), "no hint") is None


def test_long_rate_limit_gives_a_friendly_error():
    install([http_error(429, "limit", retry_after=90)])
    try:
        client().complete([], [])
        assert False
    except llm.LLMError as error:
        assert "rate limit" in str(error).lower() and "91" in str(error)


def test_reasoning_effort_only_for_gpt_oss():
    sent = install([ok_reply(), ok_reply()])
    client("openai/gpt-oss-120b").complete([], [])
    client("llama-3.3-70b-versatile").complete([], [])
    assert sent[0]["reasoning_effort"] == "low" and "reasoning_effort" not in sent[1]


def test_broken_tool_call_is_retried_and_bad_key_is_not():
    install([http_error(400, "tool_use_failed: bad"), ok_reply()])
    assert client().complete([], [])["content"] == "hello"
    install([http_error(401, "invalid key")])
    try:
        client().complete([], [])
        assert False
    except llm.LLMError as error:
        assert "401" in str(error)


def test_missing_key():
    c = llm.LLMClient(api_key=None, base_url="http://x", model="m")
    c.api_key = None
    try:
        c.complete([], [])
        assert False
    except llm.LLMError as error:
        assert "API key" in str(error)


def test_sends_a_real_user_agent_and_omits_empty_tools():
    HEADERS.clear()
    sent = install([ok_reply()])
    client().complete([{"role": "user", "content": "hi"}], [])
    assert HEADERS[0].get_header("User-agent") == llm.LLMClient.USER_AGENT     # not Python-urllib (Cloudflare blocks it)
    assert "tools" not in sent[0] and "tool_choice" not in sent[0]


def test_403_error_explains_what_to_check():
    install([http_error(403, "error code: 1010")])
    try:
        client().complete([], [])
        assert False
    except llm.LLMError as error:
        assert "403" in str(error) and "check_llm" in str(error)


if __name__ == "__main__":
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_")]
    for name, func in tests:
        func()
        print("PASS", name)
    print(len(tests), "tests passed")
