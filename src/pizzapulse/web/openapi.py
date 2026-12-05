"""OpenAPI 3.1 description of ``/api/v1`` (served at ``/api/v1/openapi.json``)."""

from __future__ import annotations

from typing import Any

_ERROR = {
    "type": "object",
    "properties": {
        "error": {"type": "string"},
        "message": {"type": "string"},
        "request_id": {"type": ["string", "null"]},
    },
    "required": ["error", "message"],
}

_ANSWER = {
    "type": "object",
    "properties": {
        "request_id": {"type": "string"},
        "conversation_id": {
            "type": "string",
            "format": "uuid",
            "description": "Send it back with the next question to ask a follow-up.",
        },
        "turn_id": {"type": ["integer", "null"]},
        "status": {"type": "string", "enum": ["answered", "clarify", "refused", "failed"]},
        "answer": {"type": "string", "description": "Plain-English answer or clarification."},
        "question": {"type": "string", "description": "The question as understood."},
        "sql": {"type": ["string", "null"], "description": "The validated, read-only SQL."},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "columns": {"type": "array", "items": {"type": "string"}},
        "rows": {"type": "array", "items": {"type": "array"}},
        "truncated": {"type": "boolean"},
        "chart": {"type": ["object", "null"]},
        "follow_ups": {"type": "array", "items": {"type": "string"}},
        "compare_question": {"type": ["string", "null"]},
        "demo_mode": {"type": "boolean"},
        "usage": {"type": "object"},
    },
    "required": ["status", "answer", "columns", "rows"],
}


def _errors(*codes: int) -> dict[str, Any]:
    text = {
        400: "Bad request",
        401: "Missing, invalid, expired or revoked token",
        403: "Account has no stores",
        429: "Rate limited (see Retry-After)",
    }
    return {
        str(c): {
            "description": text[c],
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Error"}}},
        }
        for c in codes
    }


def openapi_spec(server_url: str) -> dict[str, Any]:
    """The spec, with ``server_url`` as the server."""
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "PizzaPulse API",
            "version": "1.0.0",
            "description": (
                "Ask questions about your stores' sales, orders, items and deliveries in plain "
                "English. Answers are read-only and limited to the stores your account can see. "
                "Create a personal token on the PizzaPulse account page (API tokens)."
            ),
        },
        "servers": [{"url": server_url}],
        "security": [{"bearerAuth": []}],
        "paths": {
            "/api/v1/me": {
                "get": {
                    "summary": "Who the token belongs to and which stores it can see",
                    "operationId": "getMe",
                    "responses": {
                        "200": {
                            "description": "The token owner",
                            "content": {
                                "application/json": {
                                    "schema": {
                                        "type": "object",
                                        "properties": {
                                            "username": {"type": "string"},
                                            "display_name": {"type": "string"},
                                            "role": {"type": "string"},
                                            "stores": {
                                                "type": "array",
                                                "items": {"type": "string"},
                                            },
                                        },
                                    }
                                }
                            },
                        },
                        **_errors(401),
                    },
                }
            },
            "/api/v1/ask": {
                "post": {
                    "summary": "Ask a question about your stores",
                    "operationId": "ask",
                    "requestBody": {
                        "required": True,
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "question": {"type": "string", "maxLength": 1000},
                                        "conversation_id": {
                                            "type": "string",
                                            "format": "uuid",
                                            "description": "Continue an earlier conversation.",
                                        },
                                    },
                                    "required": ["question"],
                                },
                                "example": {"question": "How many pizzas did we sell last week?"},
                            }
                        },
                    },
                    "responses": {
                        "200": {
                            "description": "An answer, a clarifying question, or a refusal",
                            "content": {
                                "application/json": {
                                    "schema": {"$ref": "#/components/schemas/Answer"}
                                }
                            },
                        },
                        **_errors(400, 401, 403, 429),
                    },
                }
            },
        },
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "A personal API token (ppat_…).",
                }
            },
            "schemas": {"Answer": _ANSWER, "Error": _ERROR},
        },
    }
