"""Discover models and send one short, independent probe per configured API key."""

from __future__ import annotations

import argparse
import json
import re
import socket
import ssl
import sys
from collections.abc import Sequence
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pizzapulse.config import (  # noqa: E402
    OPENROUTER_PREFERRED,
    ConfigError,
    FreeProvider,
    load_free_llm_settings,
)

PROMPT = "Reply with OK"
LABELS = {"gemini": "Gemini", "groq": "Groq", "openrouter": "OpenRouter"}
BASE = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
}


class CheckError(Exception):
    """An error safe to display after redaction."""


def mask(text: str, secrets: Sequence[str]) -> str:
    # Mask BEFORE truncation, including echoes from malformed/non-JSON responses.
    for key in secrets:
        if key:
            for variant in (key, quote(key, safe=""), json.dumps(key)[1:-1]):
                text = text.replace(variant, "[masked]")
    text = re.sub(r"(?i)(?:proxy-)?authorization\b[^\r\n]*", "[masked header]", text)
    text = re.sub(
        r'(?i)(?:x-goog-api-key|api[_-]?key|access_token|bearer)\b["\s:=]+[^\s",}]+',
        "[masked]",
        text,
    )
    text = re.sub(r"(?:AIza|AQ\.|gsk_|sk-or-|sk-)[\w.-]{8,}", "[masked]", text)
    return " ".join(text.split()).encode("ascii", "backslashreplace").decode("ascii")


def failure(status: int, detail: str) -> str:
    lower = detail.lower()
    if any(
        word in lower
        for word in ("data policy", "privacy settings", "data collection", "data privacy")
    ):
        return "provider privacy policy blocked routing (https://openrouter.ai/settings/privacy)"
    if status == 429 or "resource_exhausted" in lower:
        return "rate limit or quota"
    if status == 401 or "api_key_invalid" in lower or "api key not valid" in lower:
        return "invalid key"
    if status == 403:
        return "access denied or restricted key"
    if status == 402:
        return "billing or free quota unavailable"
    if status == 404:
        return "wrong model or endpoint"
    if status >= 500:
        return "provider server error"
    return "provider error"


def shape(value: Any, depth: int = 0) -> str:
    if isinstance(value, dict) and depth < 5:
        return "{" + ", ".join(f"{k}:{shape(v,depth+1)}" for k, v in list(value.items())[:15]) + "}"
    if isinstance(value, list):
        return "[" + (shape(value[0], depth + 1) if value and depth < 5 else "") + "]"
    return type(value).__name__


class Probe:
    def __init__(self, provider: FreeProvider, timeout: int, secrets: Sequence[str], verbose: bool):
        self.provider = provider
        self.timeout = timeout
        self.secrets = secrets
        self.verbose = verbose
        self.url = BASE[provider.name] + "/models"
        self.model = "(discovery)"
        self.status: int | None = None

    def show(self, text: str, limit: int | None = None) -> None:
        sys.stdout.write(mask(text, self.secrets)[:limit] + "\n")

    def request(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        name = self.provider.name
        self.url = BASE[name] + path
        self.status = None
        headers = {"Content-Type": "application/json"}
        if name == "gemini":
            headers["x-goog-api-key"] = self.provider.api_key
        elif name == "groq" or body is not None:
            headers["Authorization"] = "Bearer " + self.provider.api_key
        conn = HTTPSConnection(urlsplit(self.url).netloc, timeout=self.timeout)
        try:
            conn.request(
                "GET" if body is None else "POST",
                urlsplit(BASE[name]).path + path,
                body=json.dumps(body) if body is not None else None,
                headers=headers,
            )
            response = conn.getresponse()
            self.status = response.status
            raw = response.read().decode("utf-8", "replace")
        finally:
            conn.close()
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
        if self.verbose:
            self.show(f"  HTTP {self.status} {self.url} model={self.model}")
            # Normalize JSON escapes before masking echoed headers and credentials.
            preview = json.dumps(data, ensure_ascii=False) if data is not None else raw
            self.show("  body=" + preview, 506)
        if name == "openrouter" and body is not None:
            self.show("  response shape=" + shape(data), 950)
        error = data.get("error") if isinstance(data, dict) else None
        if self.status != 200 or error is not None:
            if isinstance(error, dict):
                detail = " ".join(
                    str(error[k]) for k in ("type", "status", "code", "message") if k in error
                )
                metadata = error.get("metadata")
                if isinstance(metadata, dict):
                    for field in ("provider_name", "limit_source", "raw"):
                        if metadata.get(field):
                            detail += f" {field}={metadata[field]}"
                if "API_KEY_INVALID" in raw:
                    detail = "API_KEY_INVALID " + detail
            else:
                detail = str(error or raw or "empty body")
            raise CheckError(f"{failure(self.status,detail)} - {detail}")
        if not isinstance(data, dict):
            raise CheckError("malformed reply (expected JSON object)")
        return data

    def discover(self) -> str:
        name = self.provider.name
        gemini = name == "gemini"
        path = "/models?pageSize=1000" if gemini else "/models"
        ids: list[str] = []
        usable: list[str] = []
        seen = set()
        while path not in seen:
            seen.add(path)
            page = self.request(path)
            entries = page.get("models" if gemini else "data")
            if not isinstance(entries, list):
                raise CheckError("malformed reply (missing model list)")
            for item in entries:
                if not isinstance(item, dict):
                    continue
                model = item.get("name" if gemini else "id")
                if not isinstance(model, str) or not re.fullmatch(r"[\w./:-]+", model):
                    continue
                if gemini:
                    if "generateContent" not in (item.get("supportedGenerationMethods") or []):
                        continue
                    model = model.removeprefix("models/")
                if name == "openrouter" and not model.endswith(":free"):
                    continue
                ids.append(model)
                arch = item.get("architecture") or {}
                if item.get("active") is not False and all(
                    "text" in arch.get(k, ["text"])
                    for k in ("input_modalities", "output_modalities")
                ):
                    usable.append(model)
            token = page.get("nextPageToken")
            if not gemini or not token:
                break
            path = "/models?pageSize=1000&pageToken=" + quote(token, safe="")
        self.show(f"{LABELS[name]} models ({len(ids)}): " + ", ".join(ids))
        preferences = self.provider.models
        if name == "openrouter" and preferences:
            preferences = tuple(m for m in preferences if m.endswith(":free"))
            if not preferences:
                raise CheckError("no :free model configured")
            usable = [m for m in usable if m in preferences]
        defaults = {
            "gemini": ("gemini-flash-lite-latest", "gemini-2.5-flash"),
            "groq": ("openai/gpt-oss-20b", "qwen/qwen3.8-27b", "openai/gpt-oss-120b"),
            "openrouter": OPENROUTER_PREFERRED,
        }
        for model in (*preferences, *defaults[name], *usable):
            if model in usable and not re.search(
                r"whisper|orpheus|guard|tts|image|transcribe|lyria|toolcall", model, re.I
            ):
                return model
        raise CheckError("no matching text model found")

    def generate(self) -> None:
        self.model = self.discover()
        name = self.provider.name
        if name == "gemini":
            data = self.request(
                f"/models/{quote(self.model,safe='')}:generateContent",
                {
                    "contents": [{"parts": [{"text": PROMPT}]}],
                    "generationConfig": {"maxOutputTokens": 512},
                },
            )
        else:
            body: dict[str, Any] = {
                "model": self.model,
                "messages": [{"role": "user", "content": PROMPT}],
                "max_tokens": 256,
            }
            if name == "groq" and self.model.startswith("openai/gpt-oss"):
                body["reasoning_effort"] = "low"
            data = self.request("/chat/completions", body)
        reply = extract_reply(data)
        if not re.fullmatch(r'[\s*"_.!]*OK[\s*"_.!]*', reply, re.I):
            raise CheckError("malformed reply (expected OK)")

    def run(self) -> bool:
        label = LABELS[self.provider.name]
        if not self.provider.api_key:
            self.show(f"{label}: SKIPPED (key not set)")
            return False
        try:
            self.generate()
        except CheckError as exc:
            reason = str(exc)
        except socket.gaierror:
            reason = "DNS resolution failed"
        except TimeoutError:
            reason = "network timeout"
        except ssl.SSLCertVerificationError:
            reason = "TLS certificate verification failed"
        except ssl.SSLError:
            reason = "TLS handshake error"
        except (OSError, HTTPException) as exc:
            reason = f"connection error ({type(exc).__name__}, errno={getattr(exc,'errno',None)})"
        except (ValueError, TypeError, AttributeError, IndexError, KeyError):
            reason = "malformed reply or invalid key format"
        else:
            self.show(f"{label}: PASS HTTP {self.status} model={self.model}")
            return True
        self.show(f"{label}: FAIL (HTTP {self.status or 'none'}) URL={self.url} model={self.model}")
        self.show(f"  {reason}", 500)
        return False


def extract_reply(data: dict[str, Any]) -> str:
    choices = data.get("choices") or data.get("candidates") or []
    choice = choices[0] if choices else {}
    if choice.get("error"):
        raise CheckError(f"provider error - {choice['error']}")
    message = choice.get("message") or choice.get("delta") or choice
    content = message.get("content") or choice.get("text") or data.get("output_text")
    if isinstance(content, dict):
        content = content.get("parts") or content.get("text")
    if isinstance(content, list):
        content = "".join(
            p if isinstance(p, str) else str(p.get("text") or "")
            for p in content
            if isinstance(p, (str, dict)) and not (isinstance(p, dict) and p.get("thought"))
        )
    if not isinstance(content, str) or not content.strip():
        finish = choice.get("finish_reason") or choice.get("finishReason") or "unknown"
        hint = " - token limit reached" if finish in ("length", "MAX_TOKENS") else ""
        raise CheckError(f"malformed reply (empty answer, finish={finish}){hint}")
    return content


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verbose", action="store_true", help="Show masked response previews")
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    try:
        settings = load_free_llm_settings()
    except ConfigError:
        sys.stdout.write("FAIL (check provider order and numeric settings)\n")
        return 2
    secrets = [p.api_key for p in settings.fallback_chain]
    results = [
        Probe(p, settings.timeout_s, secrets, args.verbose).run() for p in settings.providers
    ]
    return 0 if any(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
