import asyncio
from datetime import datetime, timedelta
from typing import Dict, List, Optional

import structlog
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..models.descriptor import Descriptor, JobState
from ..services.extractor import DataExtractor
from ..services.mcp_client import MCPClient, MCPClientError, MCPRetryableError
from ..services.redis_writer import RedisWriter
from .config import settings

logger = structlog.get_logger()


class JobScheduler:
    """Scheduler for managing data refresh jobs based on TTL."""

    def __init__(self, redis_writer: RedisWriter):
        self.redis_writer = redis_writer
        self.extractor = DataExtractor()
        self.jobs: Dict[str, JobState] = {}
        self.descriptors: Dict[str, Descriptor] = {}
        self.running = False
        self._tasks: List[asyncio.Task] = []

    def add_descriptor(self, descriptor: Descriptor) -> None:
        """Add or update a descriptor."""
        self.descriptors[descriptor.id] = descriptor
        
        # Initialize job state if not exists
        if descriptor.id not in self.jobs:
            self.jobs[descriptor.id] = JobState(
                id=descriptor.id,
                enabled=descriptor.enabled
            )
        else:
            # Update enabled status
            self.jobs[descriptor.id].enabled = descriptor.enabled
        
        # Schedule next run
        self._schedule_next_run(descriptor.id)
        
        logger.info("Descriptor added to scheduler", descriptor_id=descriptor.id)

    def remove_descriptor(self, descriptor_id: str) -> None:
        """Remove a descriptor from scheduling."""
        self.descriptors.pop(descriptor_id, None)
        self.jobs.pop(descriptor_id, None)
        logger.info("Descriptor removed from scheduler", descriptor_id=descriptor_id)

    def get_job_state(self, descriptor_id: str) -> Optional[JobState]:
        """Get the current state of a job."""
        return self.jobs.get(descriptor_id)

    def get_all_job_states(self) -> Dict[str, JobState]:
        """Get all job states."""
        return self.jobs.copy()

    async def start(self) -> None:
        """Start the scheduler."""
        if self.running:
            return
        
        self.running = True
        logger.info("Job scheduler started")
        
        # Start the main scheduling loop
        task = asyncio.create_task(self._scheduling_loop())
        self._tasks.append(task)

    async def stop(self) -> None:
        """Stop the scheduler."""
        if not self.running:
            return
        
        self.running = False
        
        # Cancel all tasks
        for task in self._tasks:
            task.cancel()
        
        # Wait for tasks to complete
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        
        self._tasks.clear()
        logger.info("Job scheduler stopped")

    async def force_refresh(self, descriptor_id: str) -> bool:
        """Force an immediate refresh of a specific descriptor."""
        if descriptor_id not in self.descriptors:
            logger.warning("Descriptor not found for force refresh", descriptor_id=descriptor_id)
            return False
        
        descriptor = self.descriptors[descriptor_id]
        job_state = self.jobs[descriptor_id]
        
        logger.info("Force refresh requested", descriptor_id=descriptor_id)
        
        success = await self._execute_job(descriptor, job_state)
        self._schedule_next_run(descriptor_id)
        
        return success

    async def _scheduling_loop(self) -> None:
        """Main scheduling loop."""
        try:
            while self.running:
                await self._process_due_jobs()
                await asyncio.sleep(1)  # Check every second for due jobs
        except asyncio.CancelledError:
            logger.info("Scheduling loop cancelled")
        except Exception as e:
            logger.error("Scheduling loop error", error=str(e))

    async def _process_due_jobs(self) -> None:
        """Process all jobs that are due for execution."""
        now = datetime.utcnow()
        
        for descriptor_id, job_state in self.jobs.items():
            if not job_state.enabled:
                continue
            
            # Skip if job is in backoff
            if job_state.backoff_until and now < job_state.backoff_until:
                continue
            
            # Check if job is due
            if job_state.next_run and now >= job_state.next_run:
                descriptor = self.descriptors.get(descriptor_id)
                if descriptor:
                    # Execute job in background
                    task = asyncio.create_task(
                        self._execute_job_with_scheduling(descriptor, job_state)
                    )
                    self._tasks.append(task)

    async def _execute_job_with_scheduling(self, descriptor: Descriptor, job_state: JobState) -> None:
        """Execute a job and handle scheduling."""
        try:
            await self._execute_job(descriptor, job_state)
        finally:
            self._schedule_next_run(descriptor.id)

    @retry(
        retry=retry_if_exception_type(MCPRetryableError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10)
    )
    async def _execute_job(self, descriptor: Descriptor, job_state: JobState) -> bool:
        """Execute a single job."""
        start_time = datetime.utcnow()
        job_state.last_run = start_time
        
        logger.info("Executing job", descriptor_id=descriptor.id)
        
        try:
            async with MCPClient() as mcp_client:
                # Call MCP tool
                response = await mcp_client.call_tool(descriptor.source)
                
                # Check if data has changed (ETag or timestamp)
                if self._should_skip_update(descriptor, job_state, response):
                    logger.info("Skipping update, data unchanged", descriptor_id=descriptor.id)
                    job_state.last_success = start_time
                    job_state.consecutive_failures = 0
                    job_state.backoff_until = None
                    return True
                
                # Extract data
                extracted_data = self.extractor.extract(response["data"], descriptor.extract)
                
                # Write to Redis
                await self.redis_writer.write_data(
                    descriptor.target,
                    extracted_data,
                    descriptor.ttl
                )
                
                # Update job state on success
                job_state.last_success = start_time
                job_state.consecutive_failures = 0
                job_state.backoff_until = None
                job_state.last_error = None
                
                # Update ETag/timestamp for future checks
                if response.get("etag"):
                    job_state.etag = response["etag"]
                if descriptor.timestamp_field and isinstance(extracted_data, dict):
                    job_state.timestamp = extracted_data.get(descriptor.timestamp_field)
                
                logger.info("Job completed successfully", descriptor_id=descriptor.id)
                return True
                
        except Exception as e:
            # Handle job failure
            job_state.consecutive_failures += 1
            job_state.last_error = str(e)
            
            # Apply backoff for 4xx errors
            if isinstance(e, MCPClientError) and "Client error 4" in str(e):
                backoff_seconds = min(300, 30 * (2 ** job_state.consecutive_failures))  # Max 5 minutes
                job_state.backoff_until = datetime.utcnow() + timedelta(seconds=backoff_seconds)
                logger.warning(
                    "Job failed with 4xx error, applying backoff",
                    descriptor_id=descriptor.id,
                    backoff_seconds=backoff_seconds,
                    error=str(e)
                )
            else:
                logger.error("Job failed", descriptor_id=descriptor.id, error=str(e))
            
            return False

    def _should_skip_update(self, descriptor: Descriptor, job_state: JobState, response: Dict) -> bool:
        """Check if update should be skipped based on ETag or timestamp."""
        # Check ETag
        if descriptor.etag_header and job_state.etag:
            response_etag = response.get("etag")
            if response_etag and response_etag == job_state.etag:
                return True
        
        # Check timestamp field
        if descriptor.timestamp_field and job_state.timestamp:
            try:
                extracted_data = self.extractor.extract(response["data"], descriptor.extract)
                if isinstance(extracted_data, dict):
                    current_timestamp = extracted_data.get(descriptor.timestamp_field)
                    if current_timestamp and current_timestamp == job_state.timestamp:
                        return True
            except Exception:
                # If extraction fails, don't skip the update
                pass
        
        return False

    def _schedule_next_run(self, descriptor_id: str) -> None:
        """Schedule the next run for a descriptor."""
        descriptor = self.descriptors.get(descriptor_id)
        job_state = self.jobs.get(descriptor_id)
        
        if not descriptor or not job_state:
            return
        
        # Calculate next run time based on TTL and refresh factor
        refresh_interval = int(descriptor.ttl * settings.refresh_factor)
        job_state.next_run = datetime.utcnow() + timedelta(seconds=refresh_interval)
        
        logger.debug(
            "Next run scheduled",
            descriptor_id=descriptor_id,
            next_run=job_state.next_run.isoformat(),
            refresh_interval=refresh_interval
        )