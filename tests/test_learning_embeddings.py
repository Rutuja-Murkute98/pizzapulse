"""Tests for the Voyage embedder (pizzapulse.learning.embeddings) with a fake HTTP opener."""

from __future__ import annotations

import io
import json
import urllib.error
from typing import Any

import pytest

from pizzapulse.learning import embeddings
from pizzapulse.learning.embeddings import EmbeddingError, VoyageEmbedder


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _ok(n: int, *, shuffled: bool = False) -> FakeResponse:
    data = [{"object": "embedding", "embedding": [float(i), 1.0], "index": i} for i in range(n)]
    if shuffled:
        data.reverse()
    body = {"object": "list", "data": data, "model": "voyage-4", "usage": {"total_tokens": 7}}
    return FakeResponse(json.dumps(body).encode())


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(embeddings.VOYAGE_URL, code, "err", {}, None)  # type: ignore[arg-type]


class FakeOpener:
    def __init__(self, *outcomes: Any) -> None:
        self.outcomes = list(outcomes)
        self.requests: list[Any] = []

    def __call__(self, request: Any, timeout: float) -> Any:
        self.requests.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(embeddings.time, "sleep", lambda _s: None)


def test_request_shape_and_vectors_in_input_order() -> None:
    opener = FakeOpener(_ok(2, shuffled=True))
    vectors = VoyageEmbedder("key-123", "voyage-4", timeout_s=3, opener=opener).embed(
        ["a", "b"], "document"
    )
    assert vectors == [[0.0, 1.0], [1.0, 1.0]]
    request, timeout = opener.requests[0]
    assert timeout == 3 and request.full_url == embeddings.VOYAGE_URL
    assert request.get_header("Authorization") == "Bearer key-123"
    assert json.loads(request.data) == {
        "input": ["a", "b"],
        "model": "voyage-4",
        "input_type": "document",
    }


def test_key_is_not_in_repr() -> None:
    assert "key-123" not in repr(VoyageEmbedder("key-123", opener=FakeOpener()))


def test_large_inputs_are_batched() -> None:
    n = embeddings.MAX_BATCH + 5
    opener = FakeOpener(_ok(embeddings.MAX_BATCH), _ok(5))
    vectors = VoyageEmbedder("k", opener=opener).embed([str(i) for i in range(n)], "document")
    assert len(vectors) == n and len(opener.requests) == 2


def test_rate_limit_is_retried_once() -> None:
    opener = FakeOpener(_http_error(429), _ok(1))
    assert VoyageEmbedder("k", opener=opener).embed(["q"], "query") == [[0.0, 1.0]]


@pytest.mark.parametrize("code", [400, 401])
def test_client_errors_are_not_retried(code: int) -> None:
    opener = FakeOpener(_http_error(code))
    with pytest.raises(EmbeddingError, match=str(code)):
        VoyageEmbedder("k", opener=opener).embed(["q"], "query")
    assert len(opener.requests) == 1


def test_network_failure_after_retry() -> None:
    opener = FakeOpener(urllib.error.URLError("down"), TimeoutError())
    with pytest.raises(EmbeddingError, match="reach"):
        VoyageEmbedder("k", opener=opener).embed(["q"], "query")


@pytest.mark.parametrize("body", [b'{"data": [{"index": 0}]}', b"[1, 2]", b"not json"])
def test_malformed_responses(body: bytes) -> None:
    opener = FakeOpener(FakeResponse(body), FakeResponse(body))
    with pytest.raises(EmbeddingError):
        VoyageEmbedder("k", opener=opener).embed(["q"], "query")


def test_wrong_count_is_an_error() -> None:
    with pytest.raises(EmbeddingError, match="expected 2"):
        VoyageEmbedder("k", opener=FakeOpener(_ok(1))).embed(["a", "b"], "query")


def test_api_key_required() -> None:
    with pytest.raises(ValueError):
        VoyageEmbedder("")
