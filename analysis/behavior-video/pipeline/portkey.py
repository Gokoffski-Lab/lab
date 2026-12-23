"""Minimal Portkey gateway client: list models, and one image-to-JSON request.

Portkey speaks the OpenAI chat-completions format for every provider, so one
request shape covers Gemini, GPT and Claude. The API key is read from the
environment only -- never from config.toml, never written to an artifact.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Callable

API_KEY_ENV = "PORTKEY_API_KEY"
_RETRY_STATUSES = {408, 429, 500, 502, 503, 504}
_MAX_ATTEMPTS = 4
_TIMEOUT_S = 180


class PortkeyError(RuntimeError):
    """The gateway refused a request or returned no usable text."""


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would forward the API key header to another host."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def api_key_from_env() -> str:
    key = os.environ.get(API_KEY_ENV, "").strip()
    if not key:
        raise PortkeyError(f"{API_KEY_ENV} is not set in this terminal")
    return key


def _send(request: urllib.request.Request) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(_NoRedirects())
    try:
        with opener.open(request, timeout=_TIMEOUT_S) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, exc.read()


class PortkeyClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        send: Callable[[urllib.request.Request], tuple[int, bytes]] = _send,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not base_url.startswith("https://"):
            raise PortkeyError("draft.base_url must start with https://")
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._send = send
        self._sleep = sleep

    def _call(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        request = urllib.request.Request(
            self._base_url + path,
            data=None if body is None else json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "User-Agent": "python-client/1.0",
                "x-portkey-api-key": self._api_key,
                # Portkey otherwise stores request bodies, i.e. our frames.
                "x-portkey-debug": "false",
            },
        )
        for attempt in range(1, _MAX_ATTEMPTS + 1):
            try:
                status, raw = self._send(request)
            except OSError as exc:  # includes URLError and timeouts
                status, raw = 0, str(exc).encode("utf-8")
            if status == 200:
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    raise PortkeyError("Portkey returned a response that is not JSON") from None
                if not isinstance(parsed, dict):
                    raise PortkeyError("Portkey returned an unexpected response")
                return parsed
            if status != 0 and status not in _RETRY_STATUSES:
                break
            if attempt < _MAX_ATTEMPTS:
                self._sleep(2.0**attempt)
        detail = raw.decode("utf-8", errors="replace").replace(self._api_key, "[redacted]")[:500]
        raise PortkeyError(f"Portkey request failed (HTTP {status or 'no response'}): {detail}")

    def list_models(self) -> list[str]:
        """Every model this key can reach, as the string draft.model expects."""
        ids: list[str] = []
        while True:
            page = self._call(f"/models?limit=100&offset={len(ids)}").get("data") or []
            new = [m for m in (e.get("slug") or e["id"] for e in page) if m not in ids]
            ids.extend(new)
            # Stop on a short page, or if the server ignores offset and repeats itself.
            if len(page) < 100 or not new:
                return ids

    def annotate(
        self,
        model: str,
        prompt: str,
        image_png: bytes,
        schema: dict[str, Any],
        *,
        max_output_tokens: int,
        reasoning_effort: str = "",
        structured_output: bool = True,
    ) -> tuple[str, dict[str, Any]]:
        """Returns (response text, {returned_model, usage})."""
        data_url = "data:image/png;base64," + base64.b64encode(image_png).decode("ascii")
        body: dict[str, Any] = {
            "model": model,
            "max_completion_tokens": max_output_tokens,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {"type": "text", "text": prompt},
                ],
            }],
        }
        if structured_output:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "landmarks", "strict": True, "schema": schema},
            }
        if reasoning_effort:
            body["reasoning_effort"] = reasoning_effort

        raw = self._call("/chat/completions", body)
        try:
            choice = raw["choices"][0]
            text = choice["message"]["content"]
            finish = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError):
            raise PortkeyError("Portkey returned no completion") from None
        if finish == "length":
            raise PortkeyError("the model hit draft.max_output_tokens before finishing; raise it")
        if not isinstance(text, str) or not text.strip():
            raise PortkeyError(f"{model} returned no text (finish reason: {finish})")
        return text, {"returned_model": raw.get("model"), "usage": raw.get("usage")}
