# Copyright 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Responses framing on the existing event-stream inspection lifecycle."""

from dataclasses import dataclass
from typing import Any, AsyncIterator, Optional, Tuple

from aidefense.runtime.models import InspectionConfig

from ._dependencies import require_wire_dependencies
from .client import (
    EventStreamClient,
    RequestContent,
    _inspection_config,
    _request_messages,
)
from .exceptions import StreamProtocolError
from .models import CanonicalMessage, StreamContext, StreamDirection, StreamEvent


@dataclass(frozen=True)
class _ResponsesContext(StreamContext):
    start: Any = None
    history: Tuple[CanonicalMessage, ...] = ()


class ResponsesEventStreamClient(EventStreamClient):
    """Inspect Responses content with the same events/adapters as Chat streaming.

    Request events map to ``input`` and response events map to ``output``.
    Optional ``input`` history accompanies only the first response event and
    is never sent as a separate request scan. No provider lookup is performed.
    """

    _stream_rpc = "InspectResponsesStream"
    _requires_request_response_pair = False

    def _make_stub(self, channel: Any) -> Any:
        if self._stub_factory is not None:
            return self._stub_factory(channel)
        from ._grpc import ResponsesInspectionServiceStub

        return ResponsesInspectionServiceStub(channel)

    async def inspect(
        self,
        events: Any,
        *,
        context: StreamContext,
        input: Optional[RequestContent] = None,
        metadata: Optional[dict] = None,
        tools: Optional[list] = None,
        policy_id: Optional[str] = None,
        inspection_config: Optional[InspectionConfig] = None,
        **kwargs: Any,
    ) -> AsyncIterator[Any]:
        """Use Chat streaming arguments plus optional Responses start/history.

        ``events`` may contain request-only, response-only, or request then
        response content. Use ``input`` only for response-only inspection;
        otherwise supply history in request events. ``metadata`` and ``tools``
        use the Responses gRPC JSON shape. Output events must be new fragments,
        not cumulative provider snapshots.
        """

        context.validate()
        _, parse_dict, _, _ = require_wire_dependencies()
        from aidefense.pydantic.runtime.ai_defense.inspection_grpc.v1 import (
            responses_stream_pb2 as wire,
        )

        start = parse_dict(
            {
                "metadata": metadata or {},
                "tools": tools or [],
                "policy_id": policy_id or "",
            },
            wire.ResponsesInspectStreamStart(),
        )
        if inspection_config is not None:
            parse_dict(_inspection_config(inspection_config).model_dump(), start.config)
        if not start.metadata.client_transaction_id:
            start.metadata.client_transaction_id = context.request_id
        history = _request_messages(input) if input is not None else ()
        invocation = _ResponsesContext(
            session_id=context.session_id,
            request_id=context.request_id,
            conversation_id=context.conversation_id,
            actor_id=context.actor_id,
            start=start,
            history=history,
        )
        approved = super().inspect(
            events,
            context=invocation,
            inspection_config=inspection_config,
            **{"source": "responses", **kwargs},
        )
        try:
            async for event in approved:
                yield event
        finally:
            await approved.aclose()

    @staticmethod
    def _start_frame(
        context: _ResponsesContext, config: Optional[InspectionConfig]
    ) -> Any:
        from aidefense.pydantic.runtime.ai_defense.inspection_grpc.v1 import (
            responses_stream_pb2 as wire,
        )

        return wire.ResponsesInspectStreamRequest(start=context.start)

    @staticmethod
    def _request_frame(
        event: StreamEvent,
        sequence: int,
        source: str,
        is_final: bool,
        context: _ResponsesContext,
    ) -> Any:
        _, parse_dict, _, _ = require_wire_dependencies()
        from aidefense.pydantic.runtime.ai_defense.inspection_grpc.v1 import (
            responses_stream_pb2 as wire,
        )

        if context.history and event.direction is StreamDirection.REQUEST:
            raise StreamProtocolError(
                "input history is only valid for response-only inspection"
            )
        content = [message.model_dump() for message in event.messages]
        payload = {
            "sequence": sequence,
            "direction": event.direction.value,
            "is_final": is_final,
            (
                "input" if event.direction is StreamDirection.REQUEST else "output"
            ): content,
        }
        if sequence == 1 and context.history:
            payload["input"] = [message.model_dump() for message in context.history]
        return parse_dict({"event": payload}, wire.ResponsesInspectStreamRequest())
