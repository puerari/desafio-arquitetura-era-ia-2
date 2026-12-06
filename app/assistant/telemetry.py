"""Traces da aplicação, exportados por OTLP/HTTP para o OpenTelemetry Collector.

Política de captura de conteúdo (ADR 0005), decidida só pelo APP_ENV:
- production (e qualquer valor que não seja development): nenhum conteúdo vai para o trace,
  nem a pergunta, nem as mensagens enviadas ao modelo, nem a resposta;
- development: as mensagens enviadas ao modelo (system e user), a pergunta e a resposta vão,
  para o suporte investigar.
Em qualquer ambiente, CPF e salário são redigidos no Collector antes de chegar ao Jaeger
(otel/collector.yaml).
"""

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from . import config

CAPTURE_CONTENT = config.APP_ENV == "development"


def setup() -> None:
    resource = Resource.create({"service.name": config.OTEL_SERVICE_NAME,
                                "deployment.environment.name": config.APP_ENV})
    provider = TracerProvider(resource=resource)
    exporter = OTLPSpanExporter(endpoint=f"{config.OTEL_EXPORTER_OTLP_ENDPOINT}/v1/traces")
    provider.add_span_processor(BatchSpanProcessor(exporter, schedule_delay_millis=1000))
    trace.set_tracer_provider(provider)


def capture(span: trace.Span, key: str, value: str) -> None:
    """Grava um atributo de conteúdo só quando o ambiente permite."""
    if CAPTURE_CONTENT:
        span.set_attribute(key, value)


tracer = trace.get_tracer("assistant")
