# Copyright 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

from unittest.mock import AsyncMock

import pytest

from aidefense.exceptions import ApiError, SDKError, ValidationError
from aidefense.validation.client import _Api


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "error_type"),
    [(400, ValidationError), (401, SDKError), (503, ApiError)],
)
@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"message": "service unavailable"}, "service unavailable"),
        ({}, "Unknown error"),
        ("service unavailable", "service unavailable"),
        ("", "Unknown error"),
        (None, "Unknown error"),
        (["unavailable"], "Unknown error"),
        (42, "Unknown error"),
        (False, "Unknown error"),
    ],
)
async def test_validation_error_response_shape(status, error_type, payload, message):
    response = AsyncMock()
    response.status = status
    response.json.return_value = payload

    with pytest.raises(error_type) as exc:
        await _Api._handle_error(None, response, "request-123")

    assert type(exc.value) is error_type
    assert exc.value.status_code == status
    assert str(exc.value).endswith(message)
    if isinstance(exc.value, ApiError):
        assert exc.value.request_id == "request-123"


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["gateway unavailable", ""])
async def test_validation_non_json_error_preserves_text_fallback(text):
    response = AsyncMock()
    response.status = 502
    response.json.side_effect = ValueError("invalid JSON")
    response.text.return_value = text

    with pytest.raises(ApiError) as exc:
        await _Api._handle_error(None, response, "request-456")

    assert exc.value.status_code == 502
    assert exc.value.request_id == "request-456"
    assert str(exc.value).endswith(text or "Unknown error")
