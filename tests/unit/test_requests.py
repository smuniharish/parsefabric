"""Request objects validate their fields when they are built."""

from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import create_autospec

import pytest

import parsefabric
from parsefabric import Aggregate, ParseContext, ParseEngine
from parsefabric.builtins import ApplicationLogParser
from parsefabric.capabilities import ParserCapabilities
from parsefabric.codecs import AggregateCodec
from parsefabric.errors import CapabilityError
from parsefabric.execution import ExecutionBackend
from parsefabric.models import ParseResult
from parsefabric.observability import ObservabilitySink
from parsefabric.parser import SemanticParser
from parsefabric.provenance import ProvenanceRecorder
from parsefabric.requests import (
    AggregateRequest,
    BatchParseRequest,
    DeserializeRequest,
    MaterializeRequest,
    MergeRequest,
    ParseInput,
    ParseRequest,
    SerializeRequest,
)

PARSER = ApplicationLogParser()
NOT_A_PARSER: Any = object()
NOT_A_CONTEXT: Any = "context"


class _Serial(SemanticParser):
    def __init__(self) -> None:
        super().__init__(name="serial")

    @property
    def capabilities(self) -> ParserCapabilities:
        return ParserCapabilities(parallel_safe=False)

    async def parse(self, source: object, *, context: ParseContext | None = None) -> ParseResult:
        return ParseResult()


async def _events() -> AsyncIterator[Any]:
    yield None


def test_requests_accept_valid_fields() -> None:
    context = ParseContext(source_id="a")
    assert ParseInput("x", context).context is context
    assert ParseRequest(parser=PARSER, source="x").context is None
    batch = BatchParseRequest(parser=PARSER, inputs=[], max_concurrency=4, continue_on_error=True)
    assert (batch.max_concurrency, batch.continue_on_error) == (4, True)
    assert BatchParseRequest(parser=_Serial(), inputs=iter(())).max_concurrency == 1
    assert AggregateRequest(parser=PARSER, events=_events()).parser is PARSER
    assert MergeRequest(parser=PARSER, aggregates=()).aggregates == ()
    assert MaterializeRequest(parser=PARSER, source="x", aggregates=[], context=context).context


@pytest.mark.parametrize(
    "build",
    [
        lambda: ParseRequest(parser=NOT_A_PARSER, source="x"),
        lambda: BatchParseRequest(parser=NOT_A_PARSER, inputs=[]),
        lambda: AggregateRequest(parser=NOT_A_PARSER, events=[]),
        lambda: MergeRequest(parser=NOT_A_PARSER, aggregates=[]),
        lambda: MaterializeRequest(parser=NOT_A_PARSER, source="x", aggregates=[]),
    ],
)
def test_requests_reject_a_non_parser(build: Any) -> None:
    with pytest.raises(TypeError, match="parser must be a Parser"):
        build()


@pytest.mark.parametrize(
    "build",
    [
        lambda: ParseInput("x", NOT_A_CONTEXT),
        lambda: ParseRequest(parser=PARSER, source="x", context=NOT_A_CONTEXT),
        lambda: MaterializeRequest(parser=PARSER, source="x", aggregates=[], context=NOT_A_CONTEXT),
    ],
)
def test_requests_reject_a_non_context(build: Any) -> None:
    with pytest.raises(TypeError, match="context must be a ParseContext or None"):
        build()


@pytest.mark.parametrize("value", ["text", b"bytes", bytearray(b"x"), 1, None])
@pytest.mark.parametrize(
    ("name", "build"),
    [
        ("inputs", lambda value: BatchParseRequest(parser=PARSER, inputs=value)),
        ("events", lambda value: AggregateRequest(parser=PARSER, events=value)),
        ("aggregates", lambda value: MergeRequest(parser=PARSER, aggregates=value)),
    ],
)
def test_streams_must_be_non_text_iterables(name: str, build: Any, value: object) -> None:
    with pytest.raises(TypeError, match=f"{name} must be a synchronous or asynchronous iterable"):
        build(value)


@pytest.mark.parametrize("value", [0, -1, 1.0, True, "2"])
def test_batch_concurrency_must_be_a_positive_integer(value: object) -> None:
    with pytest.raises(ValueError, match="max_concurrency must be a positive integer"):
        # pyrefly: ignore[bad-argument-type]
        BatchParseRequest(parser=PARSER, inputs=[], max_concurrency=value)


def test_batch_continue_on_error_must_be_a_bool() -> None:
    with pytest.raises(TypeError, match="continue_on_error must be a bool"):
        # pyrefly: ignore[bad-argument-type]
        BatchParseRequest(parser=PARSER, inputs=[], continue_on_error=1)


def test_batch_concurrency_requires_a_parallel_safe_parser() -> None:
    with pytest.raises(CapabilityError):
        BatchParseRequest(parser=_Serial(), inputs=[], max_concurrency=2)


@pytest.mark.parametrize("value", ["text", b"x", bytearray(b"x"), 1, _events()])
def test_materialize_aggregates_must_be_a_synchronous_iterable(value: object) -> None:
    with pytest.raises(TypeError, match="aggregates must be an iterable"):
        # pyrefly: ignore[bad-argument-type]
        MaterializeRequest(parser=PARSER, source="x", aggregates=value)


def test_requests_are_immutable() -> None:
    request = ParseRequest(parser=PARSER, source="x")
    with pytest.raises(AttributeError):
        # pyrefly: ignore[read-only]
        request.source = "y"


@pytest.mark.parametrize(
    ("operation", "kind"),
    [
        ("parse", ParseRequest),
        ("parse_stream", BatchParseRequest),
        ("parse_batch", BatchParseRequest),
        ("aggregate", AggregateRequest),
        ("merge_aggregates", MergeRequest),
        ("materialize", MaterializeRequest),
        ("serialize", SerializeRequest),
        ("deserialize", DeserializeRequest),
    ],
)
@pytest.mark.parametrize("invalid", [None, object(), ParseInput("x")])
async def test_engine_rejects_wrong_request_before_doing_work(
    operation: str, kind: type, invalid: object
) -> None:
    backend = create_autospec(ExecutionBackend, instance=True)
    codec = create_autospec(AggregateCodec, instance=True)
    sink = create_autospec(ObservabilitySink, instance=True)
    provenance = create_autospec(ProvenanceRecorder, instance=True)
    engine = ParseEngine(backend=backend, codec=codec, sink=sink, provenance=provenance)
    method = getattr(engine, operation)
    message = rf"^request must be a {kind.__name__}$"
    if operation == "parse_stream":
        with pytest.raises(TypeError, match=message):
            method(invalid)
    else:
        with pytest.raises(TypeError, match=message):
            await method(invalid)
    for component in (backend, codec, sink, provenance):
        assert not component.mock_calls


@pytest.mark.parametrize("value", [None, "text", b"text", bytearray(), 2, _events(), [object()]])
def test_serialize_request_rejects_invalid_aggregates(value: Any) -> None:
    with pytest.raises(TypeError, match="aggregates must"):
        SerializeRequest(value)


@pytest.mark.parametrize(
    ("indent", "error"),
    [(-1, ValueError), (False, TypeError), (2.5, TypeError), ("  ", TypeError)],
)
def test_serialize_request_rejects_invalid_indentation(indent: Any, error: type[Exception]) -> None:
    with pytest.raises(error, match="indent"):
        SerializeRequest((), indent=indent)


@pytest.mark.parametrize(
    ("data", "error"),
    [
        (None, TypeError),
        (bytearray(b"document"), TypeError),
        (42, TypeError),
        ("", ValueError),
        ("\u2003\n", ValueError),
        (b"", ValueError),
        (b"\t ", ValueError),
    ],
)
def test_deserialize_request_rejects_invalid_documents(data: Any, error: type[Exception]) -> None:
    with pytest.raises(error, match="data"):
        DeserializeRequest(data)


async def test_serialization_requests_capture_data_and_pass_it_unchanged_to_codec() -> None:
    item = Aggregate("item", 1, None, None)
    aggregates = [item]
    request = parsefabric.SerializeRequest(iter(aggregates), indent=0)
    aggregates.clear()
    document = b"  custom document  "
    decode = parsefabric.DeserializeRequest(document)
    codec = create_autospec(AggregateCodec, instance=True)
    codec.encode.return_value = document.decode()
    codec.decode.return_value = (item,)
    engine = ParseEngine(codec=codec)

    for model in (request, decode):
        with pytest.raises(AttributeError):
            setattr(model, next(iter(model.__slots__)), None)
    assert await engine.serialize(request) == document.decode()
    codec.encode.assert_awaited_once_with((item,), indent=0)
    assert await engine.deserialize(decode) == (item,)
    codec.decode.assert_awaited_once_with(document)
