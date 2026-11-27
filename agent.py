import os
import json
from datetime import datetime, timezone
from statistics import mean
from typing import TypedDict

from dotenv import load_dotenv
from langchain.tools import tool
from langchain.chat_models import init_chat_model
from langgraph.graph import StateGraph, START, END

from schemas import (
    Anomaly,
    Insights,
    LogRecord,
    Recommendation,
    Recommendations,
    Report,
    ServiceStatusSummary,
    Severity,
    Status,
)


load_dotenv()

# Model as "provider:name" (e.g. google_genai:gemini-3.8-flash) so it can change
# without code edits; `api_key` is the alias every LangChain provider accepts
model = init_chat_model(
    os.environ["AI_MODEL"],
    temperature=0,
    api_key=os.environ["AI_API_KEY"],
)

json_file = json.load(open("rapport.json"))


# What the caller passes to graph.invoke
class InputState(TypedDict):
    logs: list[dict]


# State shared by every node: each node reads it and returns the keys it updates.
# Keys are required because the graph order guarantees they are set before being read
class State(InputState):
    records: list[LogRecord]
    insights: Insights
    service_status_summary: ServiceStatusSummary
    anomalies: list[Anomaly]
    recommendations: list[Recommendation]
    report: Report


# Step 1: plain Python, no LLM: the numbers must be exact and it costs 0 tokens
def ingest(state: State) -> dict:
    records = [LogRecord.model_validate(raw) for raw in state["logs"]]
    if not records:
        raise ValueError("rapport.json ne contient aucun log")

    latest = max(records, key=lambda r: r.timestamp)

    insights = Insights(
        average_latency_ms=round(mean(r.latency_ms for r in records), 2),
        max_cpu_usage=max(r.cpu_usage for r in records),
        max_memory_usage=max(r.memory_usage for r in records),
        error_rate=round(mean(r.error_rate for r in records), 4),
        uptime_seconds=latest.uptime_seconds,
    )

    # Current state of each service = its status in the most recent log
    summary = {"online": [], "degraded": [], "offline": []}
    for service, status in latest.service_status.items():
        summary[status].append(service)

    return {
        "records": records,
        "insights": insights,
        "service_status_summary": ServiceStatusSummary(**summary),
    }


# Alert thresholds: common ops defaults, the data stays well below them outside spikes
THRESHOLDS = {
    "cpu_usage": 85,
    "memory_usage": 85,
    "disk_usage": 85,
    "latency_ms": 250,
    "io_wait": 10,
    "error_rate": 0.05,
    "temperature_celsius": 80,
}


# A service down is worse than a slow one; "online" is never an incident
SERVICE_SEVERITY: dict[Status, Severity] = {"offline": "high", "degraded": "medium"}


def severity(value: float, threshold: float) -> Severity:
    # One rule for every metric: how far the peak goes above its threshold
    ratio = value / threshold
    if ratio >= 1.15:
        return "high"
    if ratio >= 1.05:
        return "medium"
    return "low"


# Step 2: plain Python too, comparing numbers to thresholds needs no LLM
def detect_anomalies(state: State) -> dict:
    anomalies = []
    for metric, threshold in THRESHOLDS.items():
        values = [getattr(r, metric) for r in state["records"]]
        over = [v for v in values if v > threshold]
        if not over:
            continue
        peak = max(over)
        anomalies.append(Anomaly(
            metric=metric,
            value=peak,
            threshold=threshold,
            severity=severity(peak, threshold),
            description=f"{metric} a dépassé {threshold} dans {len(over)}/{len(values)} relevés (pic : {peak})",
        ))

    # Service incidents: service_status_summary only shows the current state,
    # so past outages would vanish from the report without these anomalies
    records = state["records"]
    services = sorted({s for r in records for s in r.service_status})
    for service in services:
        for status, sev in SERVICE_SEVERITY.items():
            count = sum(1 for r in records if r.service_status.get(service) == status)
            if not count:
                continue
            percent = round(100 * count / len(records), 1)
            anomalies.append(Anomaly(
                metric=f"service_status.{service}",
                value=percent,
                threshold=0,
                severity=sev,
                # Logs are snapshots every 30 min: we know the share of snapshots, not the real downtime
                description=f"{service} {status} dans {count}/{len(records)} relevés ({percent} % des relevés)",
            ))
    return {"anomalies": anomalies}


RECOMMEND_PROMPT = """Tu es un ingénieur SRE senior. Voici l'analyse des logs d'infrastructure d'une PME.

Indicateurs globaux :
{insights}

Anomalies détectées :
{anomalies}

Statut actuel des services :
{services}

Propose des actions concrètes pour optimiser la performance de l'infrastructure
(répartition de charge, ajustement des ressources, cache, etc.).

Règles :
- Chaque anomalie listée doit être couverte par au moins une recommandation
  (une recommandation peut en couvrir plusieurs).
- Donne des paramètres chiffrés dans chaque recommandation : ce sont les réglages à appliquer
  (ex. {{"replicas": 3}}, {{"maxmemory": "4GB"}}), pas les objectifs à atteindre ni les valeurs mesurées.
- La valeur d'une anomalie est un pic (sauf service_status.* : % des relevés où le service
  était dans ce statut), les indicateurs globaux sont des moyennes :
  ne les confonds pas dans benefit_estimate.
- Un service offline ou degraded est un problème de disponibilité : propose une action
  de haute disponibilité (réplication, failover, redondance), pas seulement d'optimisation.
- Rédige en français correct, avec les accents."""


# Step 3: the only LLM call, turning anomalies into actions needs reasoning, not maths.
def recommend(state: State) -> dict:
    if not state["anomalies"]:
        return {"recommendations": []}

    prompt = RECOMMEND_PROMPT.format(
        insights=state["insights"].model_dump_json(),
        anomalies=json.dumps([a.model_dump() for a in state["anomalies"]], ensure_ascii=False),
        services=state["service_status_summary"].model_dump_json(),
    )
    response = model.with_structured_output(Recommendations).invoke(prompt)
    assert isinstance(response, Recommendations)
    return {"recommendations": response.recommendations}


# Step 4: plain Python, assembles the output.json expected by the spec.
def build_report(state: State) -> dict:
    report = Report(
        # Report generation time, same ISO 8601 "Z" format as the input logs
        timestamp=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        insights=state["insights"],
        anomalies=state["anomalies"],
        recommendations=state["recommendations"],
        service_status_summary=state["service_status_summary"],
    )
    return {"report": report}


builder = StateGraph(State, input_schema=InputState)
builder.add_node("ingest", ingest)
builder.add_node("detect_anomalies", detect_anomalies)
builder.add_node("recommend", recommend)
builder.add_node("build_report", build_report)
builder.add_edge(START, "ingest")
builder.add_edge("ingest", "detect_anomalies")
builder.add_edge("detect_anomalies", "recommend")
builder.add_edge("recommend", "build_report")
builder.add_edge("build_report", END)
graph = builder.compile()


if __name__ == "__main__":
    result = graph.invoke({"logs": json_file})
    with open("output.json", "w", encoding="utf-8") as f:
        f.write(result["report"].model_dump_json(indent=2))
    print("Rapport écrit dans output.json")
