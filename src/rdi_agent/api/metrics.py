from datetime import datetime
from typing import Dict, Any

from fastapi import APIRouter, Depends
from prometheus_client import Counter, Histogram, Gauge, generate_latest, CONTENT_TYPE_LATEST
from fastapi.responses import Response
import structlog

from ..core.scheduler import JobScheduler

logger = structlog.get_logger()

# Prometheus metrics
job_success_counter = Counter(
    'rdi_agent_job_success_total',
    'Total number of successful job executions',
    ['descriptor_id']
)

job_failure_counter = Counter(
    'rdi_agent_job_failure_total', 
    'Total number of failed job executions',
    ['descriptor_id', 'error_type']
)

job_duration_histogram = Histogram(
    'rdi_agent_job_duration_seconds',
    'Time spent executing jobs',
    ['descriptor_id']
)

data_staleness_gauge = Gauge(
    'rdi_agent_data_staleness_seconds',
    'Age of cached data in seconds',
    ['descriptor_id']
)

descriptors_total_gauge = Gauge(
    'rdi_agent_descriptors_total',
    'Total number of descriptors'
)

descriptors_enabled_gauge = Gauge(
    'rdi_agent_descriptors_enabled',
    'Number of enabled descriptors'
)

consecutive_failures_gauge = Gauge(
    'rdi_agent_consecutive_failures',
    'Number of consecutive failures per descriptor',
    ['descriptor_id']
)

# Global scheduler reference
scheduler: JobScheduler = None


def get_scheduler() -> JobScheduler:
    """Get scheduler instance for metrics collection."""
    return scheduler


def set_scheduler_for_metrics(sched: JobScheduler) -> None:
    """Set scheduler instance for metrics collection."""
    global scheduler
    scheduler = sched


router = APIRouter()


@router.get("/metrics")
async def get_metrics() -> Response:
    """Prometheus metrics endpoint."""
    # Update gauges with current state
    await update_metrics()
    
    # Generate Prometheus format
    metrics_data = generate_latest()
    return Response(
        content=metrics_data,
        media_type=CONTENT_TYPE_LATEST
    )


async def update_metrics() -> None:
    """Update Prometheus metrics with current job states."""
    if not scheduler:
        return
    
    job_states = scheduler.get_all_job_states()
    now = datetime.utcnow()
    
    # Update descriptor counts
    descriptors_total_gauge.set(len(job_states))
    descriptors_enabled_gauge.set(sum(1 for js in job_states.values() if js.enabled))
    
    # Update per-descriptor metrics
    for descriptor_id, job_state in job_states.items():
        # Update consecutive failures
        consecutive_failures_gauge.labels(descriptor_id=descriptor_id).set(
            job_state.consecutive_failures
        )
        
        # Calculate data staleness
        if job_state.last_success:
            staleness = (now - job_state.last_success).total_seconds()
            data_staleness_gauge.labels(descriptor_id=descriptor_id).set(staleness)


def record_job_success(descriptor_id: str, duration: float) -> None:
    """Record a successful job execution."""
    job_success_counter.labels(descriptor_id=descriptor_id).inc()
    job_duration_histogram.labels(descriptor_id=descriptor_id).observe(duration)


def record_job_failure(descriptor_id: str, error_type: str) -> None:
    """Record a failed job execution."""
    job_failure_counter.labels(descriptor_id=descriptor_id, error_type=error_type).inc()