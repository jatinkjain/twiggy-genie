"""Talks to an LLM through the OpenAI-style 'chat completions' API.

Groq, OpenRouter, Gemini (OpenAI mode) and OpenAI all speak this same format, so only
three settings change between them (put them in .env):
    GROQ_API_KEY or LLM_API_KEY,  LLM_BASE_URL,  LLM_MODEL
We use only the standard library (urllib), so there is nothing extra to install.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path


def load_env_file():
    """Read KEY=value lines from the .env file in the project root (if it exists)."""
    path = Path(__file__).resolve().parent.parent / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class LLMError(Exception):
    """The AI service failed (bad key, rate limit, network...)."""


def _wait_seconds(error, body):
    """How long the API asks us to wait after a 429 (rate limit). None if unknown."""
    header = error.headers.get("retry-after") if error.headers else None
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    match = re.search(r"try again in ([\d.]+)(ms|s)\b", body)
    if match:
        value = float(match.group(1))
        return value / 1000 if match.group(2) == "ms" else value
    return None


class LLMClient:
    # Python's default User-Agent ("Python-urllib/3.x") is blocked by the Cloudflare firewall in front of
    # many APIs (HTTP 403, "error code: 1010"). A normal, named User-Agent fixes that.
    USER_AGENT = "TwiggyGenie/1.0 (+python)"
    MAX_WAIT_SECONDS = 25       # if the API asks us to wait longer than this, we stop and tell the user

    def __init__(self, api_key=None, base_url=None, model=None):
        load_env_file()
        self.api_key = api_key or os.getenv("LLM_API_KEY") or os.getenv("GROQ_API_KEY")
        self.base_url = (base_url or os.getenv("LLM_BASE_URL") or "https://api.groq.com/openai/v1").rstrip("/")
        self.model = model or os.getenv("LLM_MODEL") or "llama-3.3-70b-versatile"
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}   # used by the evals later

    def complete(self, messages, tools):
        """Send the conversation, get back {'content': text, 'tool_calls': [...]}."""
        if not self.api_key:
            raise LLMError("No API key. Put GROQ_API_KEY=... in the .env file.")

        body = {"model": self.model, "messages": messages, "temperature": 0.2}
        if tools:                                  # some APIs reject an empty tools list
            body["tools"] = tools
            body["tool_choice"] = "auto"
        if "gpt-oss" in self.model:
            body["reasoning_effort"] = "low"      # thinking tokens also count against the limit
        request = urllib.request.Request(
            self.base_url + "/chat/completions", data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.api_key,
                     "User-Agent": self.USER_AGENT},
        )

        last_error = "unknown error"
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=60) as response:
                    data = json.loads(response.read())
                self._count_usage(data)
                return self._parse(data)
            except urllib.error.HTTPError as error:
                text = error.read().decode(errors="ignore")[:400]
                last_error = "HTTP " + str(error.code) + ": " + text
                if error.code == 429:
                    wait = _wait_seconds(error, text)
                    if wait is None:
                        wait = 5 * (attempt + 1)
                    if wait > self.MAX_WAIT_SECONDS or attempt == 3:
                        raise LLMError("The AI is busy (rate limit). Please try again in about "
                                       + str(int(wait) + 1) + " seconds.")
                    time.sleep(wait + 0.5)
                elif error.code in (500, 502, 503) or (error.code == 400 and "tool_use_failed" in text):
                    time.sleep(1.5 * (attempt + 1))      # their hiccup, or the model wrote a broken tool call
                else:
                    if error.code in (401, 403):
                        last_error += (" | Check: (1) the API key is right, (2) the model '" + self.model
                                       + "' is allowed for this key, (3) no VPN/proxy is blocking the request."
                                       " Run: python -m scripts.check_llm")
                    break
            except (urllib.error.URLError, TimeoutError) as error:
                last_error = "network error: " + str(error)
                time.sleep(1.5 * (attempt + 1))
        raise LLMError("The AI service failed (" + last_error + ")")

    def _count_usage(self, data):
        usage = data.get("usage") or {}
        self.usage["calls"] += 1
        self.usage["prompt_tokens"] += usage.get("prompt_tokens", 0)
        self.usage["completion_tokens"] += usage.get("completion_tokens", 0)

    @staticmethod
    def _parse(data):
        message = data["choices"][0]["message"]
        calls = []
        for tc in message.get("tool_calls") or []:
            raw = tc["function"].get("arguments") or "{}"
            try:
                arguments = json.loads(raw)
                if not isinstance(arguments, dict):
                    arguments = None
            except json.JSONDecodeError:
                arguments = None           # the agent will tell the model its arguments were broken
            calls.append({"id": tc["id"], "name": tc["function"]["name"],
                          "arguments": arguments, "arguments_raw": raw})
        return {"content": message.get("content") or "", "tool_calls": calls}
