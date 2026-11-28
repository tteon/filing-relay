"""Opt-in OpenTelemetry tracing for Filing Relay's live request paths."""

from contextlib import contextmanager, nullcontext
import json
import os
from pathlib import Path

_tracer = None


class _NoSpan:
    def set_attribute(self, _key, _value):
        pass


_no_span = _NoSpan()


def configure_tracing(trace_file=None, *, export_otlp=False):
    if trace_file is None and not export_otlp:
        return
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult

    class LocalExporter(SpanExporter):
        def export(self, spans):
            with trace_file.open("a", encoding="utf-8") as out:
                for entry in spans:
                    out.write(entry.to_json(indent=None) + "\n")
            return SpanExportResult.SUCCESS

    provider = TracerProvider(resource=Resource.create({"service.name": "filing-relay"}))
    if trace_file is not None:
        trace_file = Path(trace_file)
        trace_file.parent.mkdir(parents=True, exist_ok=True)
        trace_file.touch(mode=0o600, exist_ok=True)
        provider.add_span_processor(BatchSpanProcessor(LocalExporter(), schedule_delay_millis=250))
    if export_otlp:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    global _tracer
    _tracer = provider.get_tracer("filing-relay.workbench", "1.0.0")
    return provider


def configure_from_environment():
    return configure_tracing(os.environ.get("FILING_RELAY_TRACE_FILE"),
                             export_otlp=os.environ.get("FILING_RELAY_OTLP") == "1")


def span(name, attributes=None, *, kind=None):
    if _tracer is None:
        return nullcontext(_no_span)
    return _record(name, attributes, kind)


@contextmanager
def _record(name, attributes, kind):
    from opentelemetry.trace import SpanKind

    with _tracer.start_as_current_span(name, attributes=attributes, kind=getattr(SpanKind, kind or "INTERNAL"),
                                       record_exception=False, set_status_on_exception=False) as current:
        try:
            yield current
        except Exception as exc:
            failed(current, type(exc).__name__)
            raise


def failed(current, error_type):
    if _tracer is not None:
        from opentelemetry.trace import Status, StatusCode

        current.set_attribute("error.type", error_type)
        current.set_status(Status(StatusCode.ERROR))


def trace_headers(headers):
    if _tracer is not None:
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

        TraceContextTextMapPropagator().inject(headers)
    return headers


def recent_spans(path, *, byte_limit=1024 * 1024):
    """Bound the local timeline's disk reads and discard incomplete append records."""
    if path is None or not path.is_file():
        return []
    with path.open("rb") as source:
        size = source.seek(0, 2)
        start = max(0, size - byte_limit)
        source.seek(start)
        if start:
            source.readline()
        lines = source.read(byte_limit).splitlines()
    records = []
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(record, dict) and "context" in record and "start_time" in record:
            records.append(record)
    return records
