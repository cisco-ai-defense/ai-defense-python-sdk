# Copyright 2026 Cisco Systems, Inc. and its affiliates
# SPDX-License-Identifier: Apache-2.0

"""Regenerate the Responses wire binding using bundled dependency descriptors.

Run from the repository root after installing grpcio-tools==1.69.0:
    python scripts/generate-responses-stream-proto.py
"""

import re
import sys
import tempfile
from pathlib import Path

from google.protobuf.descriptor_pb2 import FileDescriptorSet
from grpc_tools import protoc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from aidefense.pydantic.runtime.ai_defense.inspection_grpc.v1 import inspection_grpc_pb2


def main():
    descriptors = FileDescriptorSet()
    seen = set()

    def collect(descriptor):
        if descriptor.name in seen:
            return
        seen.add(descriptor.name)
        for dependency in descriptor.dependencies:
            collect(dependency)
        descriptor.CopyToProto(descriptors.file.add())

    collect(inspection_grpc_pb2.DESCRIPTOR)
    output = ROOT / "aidefense/pydantic/runtime"
    with tempfile.TemporaryDirectory() as temporary:
        dependencies = Path(temporary) / "dependencies.protoset"
        dependencies.write_bytes(descriptors.SerializeToString())
        result = protoc.main(
            [
                "protoc",
                f"-I{ROOT / 'protos'}",
                f"--descriptor_set_in={dependencies}",
                f"--python_out={output}",
                "ai_defense/inspection_grpc/v1/responses_stream.proto",
            ]
        )
        if result:
            raise SystemExit(result)
    binding = output / "ai_defense/inspection_grpc/v1/responses_stream_pb2.py"
    binding.write_text(
        re.sub(
            r"^from ai_defense\.",
            "from aidefense.pydantic.runtime.ai_defense.",
            binding.read_text(),
            flags=re.MULTILINE,
        )
    )


if __name__ == "__main__":
    main()
