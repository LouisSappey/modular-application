"""Data contracts: the input log line and the output report from the spec.

Pydantic validates the untrusted input file and guarantees output.json matches
the expected schema before it is written.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

Status = Literal["online", "degraded", "offline"]
Severity = Literal["low", "medium", "high"]


class LogRecord(BaseModel):
    timestamp: str
    cpu_usage: float
    memory_usage: float
    latency_ms: float
    disk_usage: float
    network_in_kbps: float
    network_out_kbps: float
    io_wait: float
    thread_count: int
    active_connections: int
    error_rate: float
    uptime_seconds: int
    temperature_celsius: float
    power_consumption_watts: float
    service_status: dict[str, Status]


class Insights(BaseModel):
    average_latency_ms: float
    max_cpu_usage: float
    max_memory_usage: float
    error_rate: float
    uptime_seconds: int


class Anomaly(BaseModel):
    metric: str
    value: float
    threshold: float
    severity: Severity
    description: str


class ServiceStatusSummary(BaseModel):
    online: list[str]
    degraded: list[str]
    offline: list[str]


class Recommendation(BaseModel):
    id: str = Field(description="Unique id, e.g. rec-1")
    action: str = Field(description="Concrete action to take, one sentence")
    target: str = Field(description="Component concerned, e.g. api_gateway, database, server")
    parameters: dict[str, Any] = Field(description="Concrete settings for the action, e.g. {'replicas': 3}")
    benefit_estimate: str = Field(description="Expected gain, quantified when possible")


class Recommendations(BaseModel):
    """Wrapper: structured output needs one object, not a bare list."""

    recommendations: list[Recommendation]


class Report(BaseModel):
    timestamp: str
    insights: Insights
    anomalies: list[Anomaly]
    recommendations: list[Recommendation]
    service_status_summary: ServiceStatusSummary

