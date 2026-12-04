# Copyright 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Exercise the Responses client through an actual local bidirectional RPC."""

import asyncio
import runpy
from pathlib import Path
from types import SimpleNamespace

import grpc
import pytest
import pytest_asyncio

from aidefense import Config
from aidefense.pydantic.runtime.ai_defense.inspection.v1 import inspection_pb2
from aidefense.pydantic.runtime.ai_defense.inspection_grpc.v1 import (
    inspection_grpc_pb2,
    responses_stream_pb2,
)
from aidefense.runtime import (
    CanonicalMessage,
    EventStreamConfig,
    ResponsesEventStreamClient,
    StreamContext,
    StreamDirection,
    StreamEvent,
    StreamProtocolError,
    StreamTimeoutError,
    StrandsBedrockAdapter,
    UnsafeContentError,
)
from aidefense.runtime.models import InspectionConfig, Rule, RuleName


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch):
    monkeypatch.setattr(Config, "_instances", {})


def event(text, direction=StreamDirection.RESPONSE):
    return StreamEvent(
        application_event=text,
        messages=(
            CanonicalMessage(
                role="assistant" if direction is StreamDirection.RESPONSE else "user",
                content={"text": text},
            ),
        ),
        direction=direction,
        message_id="message",
    )


def context(request_id="request"):
    return StreamContext("session", request_id, "conversation")


@pytest_asyncio.fixture
async def endpoint():
    state = SimpleNamespace(
        calls=[], action=inspection_pb2.Allow, is_safe=True, delay=0
    )

    async def inspect(frames, rpc):
        call = SimpleNamespace(frames=[], metadata=dict(rpc.invocation_metadata()))
        state.calls.append(call)
        async for frame in frames:
            call.frames.append(frame)
            if frame.HasField("event"):
                if state.delay:
                    await asyncio.sleep(state.delay)
                yield inspection_grpc_pb2.InspectionResult(
                    through_sequences=[frame.event.sequence],
                    inspect_response=inspection_pb2.InspectResponse(
                        is_safe=state.is_safe,
                        action=state.action,
                        redacted_content=(
                            "[redacted]"
                            if state.action == inspection_pb2.Redact
                            else ""
                        ),
                    ),
                )

    server = grpc.aio.server()
    server.add_generic_rpc_handlers(
        (
            grpc.method_handlers_generic_handler(
                "inspection_grpc.v1.ResponsesInspectionService",
                {
                    "InspectResponsesStream": grpc.stream_stream_rpc_method_handler(
                        inspect,
                        request_deserializer=responses_stream_pb2.ResponsesInspectStreamRequest.FromString,
                        response_serializer=inspection_grpc_pb2.InspectionResult.SerializeToString,
                    ),
                },
            ),
        )
    )
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    state.client = ResponsesEventStreamClient(
        EventStreamConfig(
            endpoint=f"127.0.0.1:{port}",
            api_key="test-key",
            tls=False,
            idle_timeout=0.5,
            absolute_timeout=2,
        )
    )
    try:
        yield state
    finally:
        await server.stop(None)


@pytest.mark.asyncio
async def test_response_history_is_context_only_and_sent_once(endpoint):
    output = [
        value
        async for value in endpoint.client.inspect(
            [event("hello "), event("world")],
            context=context(),
            input=[{"role": "user", "content": "Say hello"}],
            metadata={"model_name": "example-model"},
            tools=[{"type": "function", "function": {"name": "lookup"}}],
        )
    ]
    assert output == ["hello ", "world"]
    (call,) = endpoint.calls
    assert call.metadata["x-cisco-ai-defense-api-key"] == "test-key"
    assert call.metadata["x-aidefense-request-id"] == "request"
    start, first, last = call.frames
    assert start.start.metadata.client_transaction_id == "request"
    assert start.start.metadata.model_name == "example-model"
    assert start.start.tools[0].function.name == "lookup"
    assert first.event.direction == last.event.direction == "response"
    assert first.event.input[0].content.text == "Say hello"
    assert not last.event.input
    assert [
        first.event.output[0].content.text,
        last.event.output[0].content.text,
    ] == output
    assert [first.event.sequence, last.event.sequence] == [1, 2]
    assert not first.event.is_final and last.event.is_final


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "direction", [StreamDirection.REQUEST, StreamDirection.RESPONSE]
)
async def test_single_direction_streams(endpoint, direction):
    assert [
        value
        async for value in endpoint.client.inspect(
            [event("text", direction)],
            context=context(),
        )
    ] == ["text"]
    frame = endpoint.calls[0].frames[1].event
    assert frame.direction == direction.value
    assert bool(frame.input) == (direction is StreamDirection.REQUEST)
    assert bool(frame.output) == (direction is StreamDirection.RESPONSE)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action, is_safe, expected",
    [
        (inspection_pb2.Allow, True, "content"),
        (inspection_pb2.Allow, False, "content"),
        (inspection_pb2.Redact, False, "[redacted]"),
    ],
)
async def test_shared_verdict_handling(endpoint, action, is_safe, expected):
    endpoint.action = action
    endpoint.is_safe = is_safe
    assert [
        value
        async for value in endpoint.client.inspect(
            [event("content")],
            context=context(),
        )
    ] == [expected]


@pytest.mark.asyncio
async def test_block_does_not_release_output(endpoint):
    endpoint.action = inspection_pb2.Block
    endpoint.is_safe = False
    released = []
    with pytest.raises(UnsafeContentError):
        async for value in endpoint.client.inspect(
            [event("blocked")], context=context()
        ):
            released.append(value)
    assert not released


@pytest.mark.asyncio
async def test_same_chat_adapter_and_prompt_gate(endpoint):
    invoked = False

    def source():
        nonlocal invoked
        invoked = True
        assert len(endpoint.calls[0].frames) == 2
        return [{"data": "answer"}]

    assert [
        value
        async for value in endpoint.client.inspect(
            source,
            request="question",
            adapter=StrandsBedrockAdapter(),
            context=context(),
        )
    ] == [{"data": "answer"}]
    assert invoked
    _, prompt, response = endpoint.calls[0].frames
    assert prompt.event.direction == "request"
    assert prompt.event.input[0].content.text == "question"
    assert response.event.direction == "response"
    assert response.event.output[0].content.text == "answer"


@pytest.mark.asyncio
async def test_invocations_do_not_share_history_or_metadata(endpoint):
    async def run(name):
        return [
            value
            async for value in endpoint.client.inspect(
                [event(name)],
                context=context(name),
                input=name,
                metadata={"model_name": name},
            )
        ]

    assert await asyncio.gather(run("one"), run("two")) == [["one"], ["two"]]
    for call in endpoint.calls:
        name = call.metadata["x-aidefense-request-id"]
        assert call.frames[0].start.metadata.model_name == name
        assert call.frames[1].event.input[0].content.text == name


@pytest.mark.asyncio
async def test_rejects_history_with_request_events(endpoint):
    with pytest.raises(StreamProtocolError, match="response-only"):
        async for _ in endpoint.client.inspect(
            [event("request", StreamDirection.REQUEST)],
            context=context(),
            input="history",
        ):
            pytest.fail("invalid request must not be released")


@pytest.mark.asyncio
async def test_history_counts_toward_existing_retention_limit(endpoint):
    client = ResponsesEventStreamClient(
        EventStreamConfig(
            endpoint=endpoint.client.config.endpoint,
            api_key="test-key",
            tls=False,
            max_stream_bytes=100,
            idle_timeout=0.5,
            absolute_timeout=2,
        )
    )
    with pytest.raises(StreamProtocolError, match="retention limit"):
        async for _ in client.inspect(
            [event("output")], context=context(), input="x" * 200
        ):
            pytest.fail("oversized history must not be released")
    assert all(not frame.HasField("event") for frame in endpoint.calls[0].frames)


@pytest.mark.asyncio
async def test_uses_shared_timeout_behavior(endpoint):
    endpoint.delay = 2
    with pytest.raises(StreamTimeoutError):
        async for _ in endpoint.client.inspect([event("output")], context=context()):
            pytest.fail("unacknowledged output must not be released")


@pytest.mark.asyncio
async def test_config_and_policy_options(endpoint):
    config = InspectionConfig(enabled_rules=[Rule(rule_name=RuleName.CODE_DETECTION)])
    async for _ in endpoint.client.inspect(
        [event("output")],
        context=context(),
        inspection_config=config,
    ):
        pass
    assert (
        endpoint.calls[0].frames[0].start.config.enabled_rules[0].rule_name
        == "Code Detection"
    )

    async for _ in endpoint.client.inspect(
        [event("output")],
        context=context(),
        policy_id="0d38ac0e-2da1-4153-8daf-7d28f9ffae66",
    ):
        pass
    assert (
        endpoint.calls[1].frames[0].start.policy_id
        == "0d38ac0e-2da1-4153-8daf-7d28f9ffae66"
    )


@pytest.mark.asyncio
async def test_runnable_example_uses_sdk_auth_and_framing(
    endpoint, monkeypatch, capsys
):
    monkeypatch.setenv("AI_DEFENSE_API_KEY", "example-test-key")
    monkeypatch.setenv(
        "AI_DEFENSE_RUNTIME_URL", "http://" + endpoint.client.config.endpoint
    )
    example = Path(__file__).resolve().parents[3] / "examples/event_stream/responses.py"
    module = runpy.run_path(str(example))
    await module["main"]()
    assert capsys.readouterr().out == "This is a test!\n"
    (call,) = endpoint.calls
    assert call.metadata["x-cisco-ai-defense-api-key"] == "example-test-key"
    assert call.metadata["x-aidefense-request-id"]
    assert call.frames[1].event.input[0].content.text == "Say this is a test!"
    assert call.frames[1].event.output[0].content.text == "This is a test!"


def test_runtime_url_uses_the_existing_chat_target_normalization():
    client = ResponsesEventStreamClient(
        api_key="test-key",
        config=Config(runtime_base_url="https://inspect.example:8443/"),
    )
    assert client.config.endpoint == "inspect.example:8443"
    assert client.config.tls
