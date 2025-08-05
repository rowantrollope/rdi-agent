#!/usr/bin/env python3

import asyncio
import signal
import sys
from contextlib import asynccontextmanager

import redis.asyncio as redis
import structlog
import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from opentelemetry import trace
from opentelemetry.exporter.prometheus import PrometheusMetricReader
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

from .api import routes, metrics, web_routes
from .core.config import settings
from .core.descriptor_loader import DescriptorLoader
from .core.scheduler import JobScheduler
from .services.redis_writer import RedisWriter

# Configure structured logging
structlog.configure(
    processors=[
        structlog.stdlib.filter_by_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.UnicodeDecoder(),
        structlog.processors.JSONRenderer()
    ],
    context_class=dict,
    logger_factory=structlog.stdlib.LoggerFactory(),
    wrapper_class=structlog.stdlib.BoundLogger,
    cache_logger_on_first_use=True,
)

logger = structlog.get_logger()

# Global state
app_state = {
    "redis_client": None,
    "scheduler": None,
    "descriptor_loader": None,
}


def setup_telemetry():
    """Set up OpenTelemetry tracing and metrics."""
    if not settings.otel_enabled:
        return

    # Set up tracing
    trace.set_tracer_provider(TracerProvider())
    tracer = trace.get_tracer(__name__)
    
    # Add console exporter for development
    span_processor = BatchSpanProcessor(ConsoleSpanExporter())
    trace.get_tracer_provider().add_span_processor(span_processor)

    # Set up metrics with Prometheus
    if settings.prometheus_enabled:
        metric_reader = PrometheusMetricReader()
        MeterProvider(metric_readers=[metric_reader])

    logger.info("OpenTelemetry configured", service_name=settings.otel_service_name)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager."""
    logger.info("Starting RDI Agent", version="1.0.0")
    
    # Set up telemetry
    setup_telemetry()
    
    # Connect to Redis
    redis_client = redis.from_url(
        settings.redis_url,
        encoding='utf-8',
        decode_responses=True
    )
    app_state["redis_client"] = redis_client
    
    try:
        await redis_client.ping()
        logger.info("Connected to Redis", url=settings.redis_host)
    except Exception as e:
        logger.error("Failed to connect to Redis", error=str(e))
        sys.exit(1)
    
    # Initialize services
    redis_writer = RedisWriter(redis_client)
    scheduler = JobScheduler(redis_writer)
    descriptor_loader = DescriptorLoader()
    
    app_state["scheduler"] = scheduler
    app_state["descriptor_loader"] = descriptor_loader
    
    # Set scheduler in API routes and metrics
    routes.set_scheduler(scheduler)
    metrics.set_scheduler_for_metrics(scheduler)
    
    # Load initial descriptors
    descriptors = await descriptor_loader.load_descriptors()
    for descriptor in descriptors.values():
        scheduler.add_descriptor(descriptor)
    
    # Start scheduler
    await scheduler.start()
    
    # Start descriptor monitoring
    async def on_descriptors_changed(new_descriptors):
        """Handle descriptor changes."""
        # Remove old descriptors
        current_ids = set(scheduler.get_all_job_states().keys())
        new_ids = set(new_descriptors.keys())
        
        for removed_id in current_ids - new_ids:
            scheduler.remove_descriptor(removed_id)
        
        # Add/update descriptors
        for descriptor in new_descriptors.values():
            scheduler.add_descriptor(descriptor)
    
    await descriptor_loader.start_monitoring(on_descriptors_changed)
    
    logger.info(
        "RDI Agent started successfully",
        descriptors_loaded=len(descriptors),
        redis_host=settings.redis_host,
        http_port=settings.http_port
    )
    
    yield
    
    # Cleanup
    logger.info("Shutting down RDI Agent")
    
    await descriptor_loader.stop_monitoring()
    await scheduler.stop()
    await redis_client.close()
    
    logger.info("RDI Agent shutdown complete")


def create_app() -> FastAPI:
    """Create FastAPI application."""
    app = FastAPI(
        title="RDI Agent",
        description="Generic Data-Loader Agent for Redis-Centric Architectures",
        version="1.0.0",
        lifespan=lifespan
    )
    
    # Mount static files
    app.mount("/static", StaticFiles(directory="src/rdi_agent/static"), name="static")
    
    # Include web UI routes
    app.include_router(web_routes.router)
    
    # Include API routes
    app.include_router(routes.router, prefix="/api/v1")
    app.include_router(metrics.router)
    
    # Instrument with OpenTelemetry
    if settings.otel_enabled:
        FastAPIInstrumentor.instrument_app(app)
    
    return app


def signal_handler(signum, frame):
    """Handle shutdown signals gracefully."""
    logger.info("Received shutdown signal", signal=signum)
    sys.exit(0)


def main():
    """Main entry point."""
    # Set up signal handlers
    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)
    
    # Create and run the application
    app = create_app()
    
    uvicorn.run(
        app,
        host="0.0.0.0",
        port=settings.http_port,
        log_level=settings.log_level.lower(),
        access_log=True
    )


if __name__ == "__main__":
    main()