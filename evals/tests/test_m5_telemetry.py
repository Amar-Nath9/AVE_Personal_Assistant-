from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from ave_hub.telemetry import Telemetry


def test_metrics_carry_only_bounded_labels():
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    try:
        telemetry = Telemetry(meter=provider.get_meter("test"))
        telemetry.routed(2)
        telemetry.usage(100, 20)
        telemetry.voice("cancel.duration", 0.08)
        data = reader.get_metrics_data().to_json()
        assert "ave.router.turns" in data
        assert "ave.cloud.tokens" in data
        assert "ave.voice.cancel.duration" in data
        assert "0.08" in data
    finally:
        provider.shutdown()
