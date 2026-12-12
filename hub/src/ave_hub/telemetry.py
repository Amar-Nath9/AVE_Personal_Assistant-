"""Content-free, bounded telemetry for AVE pipeline stages."""
import asyncio
from contextlib import contextmanager
from functools import wraps
from time import monotonic

from opentelemetry import metrics, trace

SCOPE = "ave.duplex.v1"
BUCKETS = (.025, .05, .1, .2, .5, 1, 2, 5, 10, 30, 60)
STAGES = {"knowledge.retrieve", "router.select", "privacy.scrub", "tool.execute",
          "voice.stt", "voice.tts", "voice.cancel", "voice.turn"}
VOICE_TIMINGS = ("first_audio", "turn.duration", "cancel.duration", "client.first_audio", "client.mute")


class Telemetry:
    def __init__(self, meter=None, tracer=None):
        meter = meter or metrics.get_meter(SCOPE)
        self.tracer = tracer or trace.get_tracer(SCOPE)
        self.duration = meter.create_histogram("ave.stage.duration", unit="s",
                                               explicit_bucket_boundaries_advisory=BUCKETS)
        self.tiers = meter.create_counter("ave.router.turns", unit="{turn}")
        self.tokens = meter.create_counter("ave.cloud.tokens", unit="{token}")
        self.missing = meter.create_counter("ave.cloud.usage_missing", unit="{response}")
        self.terminals = meter.create_counter("ave.voice.terminals", unit="{turn}")
        self.voice_instruments = {
            name: meter.create_histogram(f"ave.voice.{name}", unit="s",
                                         explicit_bucket_boundaries_advisory=BUCKETS)
            for name in VOICE_TIMINGS
        }

    @contextmanager
    def stage(self, name):
        if name not in STAGES:
            raise ValueError("Unknown telemetry stage")
        start = monotonic()
        outcome = "error"
        with self.tracer.start_as_current_span(f"ave.{name}", record_exception=False,
                                               set_status_on_exception=False) as span:
            try:
                yield
                outcome = "ok"
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            finally:
                span.set_attribute("outcome", outcome)
                self.duration.record(monotonic() - start, {"stage": name, "outcome": outcome})

    def routed(self, tier):
        if type(tier) is int and tier in (0, 1, 2):
            self.tiers.add(1, {"tier": tier})

    def usage(self, input_tokens, output_tokens):
        if any(type(value) is not int or not 0 <= value <= 2147483647
               for value in (input_tokens, output_tokens)):
            self.missing.add(1)
            return
        self.tokens.add(input_tokens, {"direction": "input"})
        self.tokens.add(output_tokens, {"direction": "output"})

    def voice(self, name, seconds):
        if name in self.voice_instruments and 0 <= seconds <= 600:
            self.voice_instruments[name].record(seconds)


instrument = Telemetry()
_configured = False


def configure(service, endpoint):
    global _configured
    if _configured or endpoint != "http://otel-collector:4318":
        return
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource({"service.name": service, "service.version": "0.1.0"})
    tracer = TracerProvider(resource=resource)
    tracer.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint + "/v1/traces", timeout=2),
                                                 max_queue_size=256, max_export_batch_size=64))
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[
        PeriodicExportingMetricReader(OTLPMetricExporter(endpoint + "/v1/metrics", timeout=2),
                                     export_interval_millis=10000, export_timeout_millis=2000)
    ]))
    trace.set_tracer_provider(tracer)
    _configured = True


def traced(name):
    def decorate(function):
        @wraps(function)
        async def call(*args, **kwargs):
            with instrument.stage(name):
                return await function(*args, **kwargs)
        return call
    return decorate
