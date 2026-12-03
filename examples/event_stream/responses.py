# Copyright 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Inspect Responses output with optional caller-supplied history.

Install cisco-aidefense-sdk[streaming]. Set AI_DEFENSE_RUNTIME_URL to the public
gRPC URL and AI_DEFENSE_API_KEY to an EVENT_STREAM connection key.
"""

import asyncio
import os
import uuid

from aidefense import Config
from aidefense.runtime import (
    CanonicalMessage,
    ResponsesEventStreamClient,
    StreamContext,
    StreamDirection,
    StreamEvent,
)


async def main():
    client = ResponsesEventStreamClient(
        api_key=os.environ["AI_DEFENSE_API_KEY"],
        config=Config(runtime_base_url=os.environ["AI_DEFENSE_RUNTIME_URL"]),
    )
    request_id = str(uuid.uuid4())
    context = StreamContext(
        session_id=request_id,
        request_id=request_id,
        conversation_id=request_id,
    )
    events = [
        StreamEvent(
            application_event="This is a test!",
            messages=(
                CanonicalMessage(role="assistant", content={"text": "This is a test!"}),
            ),
            direction=StreamDirection.RESPONSE,
            message_id=request_id,
        )
    ]
    stream = client.inspect(
        events,
        context=context,
        input=[{"role": "user", "content": "Say this is a test!"}],
    )
    try:
        async for approved in stream:
            print(approved)
    finally:
        await stream.aclose()


if __name__ == "__main__":
    asyncio.run(main())
