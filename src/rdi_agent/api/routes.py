from datetime import datetime
from typing import Dict, Any

from fastapi import APIRouter, HTTPException, Depends
from fastapi.responses import PlainTextResponse
import structlog

from ..core.scheduler import JobScheduler
from ..models.descriptor import JobState

logger = structlog.get_logger()

# Global scheduler instance (will be set by main application)
scheduler: JobScheduler = None


def get_scheduler() -> JobScheduler:
    """Dependency to get the scheduler instance."""
    if scheduler is None:
        raise HTTPException(status_code=503, detail="Scheduler not initialized")
    return scheduler


router = APIRouter()


@router.post("/force/{descriptor_id}")
async def force_refresh(
    descriptor_id: str,
    sched: JobScheduler = Depends(get_scheduler)
) -> Dict[str, Any]:
    """Force an immediate refresh for a specific descriptor."""
    logger.info("Force refresh requested", descriptor_id=descriptor_id)
    
    success = await sched.force_refresh(descriptor_id)
    
    if not success:
        raise HTTPException(
            status_code=404, 
            detail=f"Descriptor '{descriptor_id}' not found or refresh failed"
        )
    
    job_state = sched.get_job_state(descriptor_id)
    
    return {
        "descriptor_id": descriptor_id,
        "status": "success",
        "timestamp": datetime.utcnow().isoformat(),
        "last_run": job_state.last_run.isoformat() if job_state.last_run else None,
        "next_run": job_state.next_run.isoformat() if job_state.next_run else None
    }


@router.get("/status")
async def get_status(sched: JobScheduler = Depends(get_scheduler)) -> Dict[str, Any]:
    """Get status of all descriptors with last and next run times."""
    job_states = sched.get_all_job_states()
    
    status_data = {}
    for descriptor_id, job_state in job_states.items():
        status_data[descriptor_id] = {
            "enabled": job_state.enabled,
            "last_run": job_state.last_run.isoformat() if job_state.last_run else None,
            "last_success": job_state.last_success.isoformat() if job_state.last_success else None,
            "next_run": job_state.next_run.isoformat() if job_state.next_run else None,
            "consecutive_failures": job_state.consecutive_failures,
            "last_error": job_state.last_error,
            "backoff_until": job_state.backoff_until.isoformat() if job_state.backoff_until else None
        }
    
    return {
        "timestamp": datetime.utcnow().isoformat(),
        "total_descriptors": len(job_states),
        "enabled_descriptors": sum(1 for js in job_states.values() if js.enabled),
        "descriptors": status_data
    }


@router.get("/status/{descriptor_id}")
async def get_descriptor_status(
    descriptor_id: str,
    sched: JobScheduler = Depends(get_scheduler)
) -> Dict[str, Any]:
    """Get status of a specific descriptor."""
    job_state = sched.get_job_state(descriptor_id)
    
    if not job_state:
        raise HTTPException(
            status_code=404,
            detail=f"Descriptor '{descriptor_id}' not found"
        )
    
    return {
        "descriptor_id": descriptor_id,
        "enabled": job_state.enabled,
        "last_run": job_state.last_run.isoformat() if job_state.last_run else None,
        "last_success": job_state.last_success.isoformat() if job_state.last_success else None,
        "next_run": job_state.next_run.isoformat() if job_state.next_run else None,
        "consecutive_failures": job_state.consecutive_failures,
        "last_error": job_state.last_error,
        "backoff_until": job_state.backoff_until.isoformat() if job_state.backoff_until else None,
        "etag": job_state.etag,
        "timestamp": job_state.timestamp
    }


@router.get("/healthz", response_class=PlainTextResponse)
async def health_check() -> str:
    """Liveness probe - returns OK if the service is running."""
    return "OK"


@router.get("/readyz", response_class=PlainTextResponse)
async def readiness_check(sched: JobScheduler = Depends(get_scheduler)) -> str:
    """
    Readiness probe - returns OK if the service is ready to serve traffic.
    Checks if scheduler is running and has descriptors loaded.
    """
    if not sched.running:
        raise HTTPException(status_code=503, detail="Scheduler not running")
    
    # Check if we have any descriptors loaded
    job_states = sched.get_all_job_states()
    if not job_states:
        logger.warning("No descriptors loaded")
    
    return "OK"


def set_scheduler(sched: JobScheduler) -> None:
    """Set the global scheduler instance."""
    global scheduler
    scheduler = sched