from datetime import datetime
from enum import Enum
from typing import Any, Dict, Optional, Union

from pydantic import BaseModel, Field, HttpUrl, field_validator


class HttpMethod(str, Enum):
    GET = "GET"
    POST = "POST"


class ExtractionType(str, Enum):
    JSONPATH = "jsonpath"
    JMESPATH = "jmespath"
    XPATH = "xpath"
    REGEX = "regex"


class RedisDataType(str, Enum):
    STRING = "STRING"
    HASH = "HASH"
    LIST = "LIST"
    SET = "SET"
    SORTED_SET = "SORTED_SET"
    JSON = "JSON"


class DescriptorSource(BaseModel):
    tool: str = Field(..., description="Name of the MCP tool")
    method: HttpMethod = Field(..., description="HTTP method")
    endpoint: HttpUrl = Field(..., description="API endpoint URL")
    params: Optional[Dict[str, Any]] = Field(None, description="Query parameters or request data")
    headers: Optional[Dict[str, str]] = Field(None, description="HTTP headers")
    body: Optional[Any] = Field(None, description="Request body for POST requests")
    timeout: int = Field(30, ge=1, le=300, description="Request timeout in seconds")


class DescriptorExtract(BaseModel):
    path: str = Field(..., description="Extraction path expression")
    type: ExtractionType = Field(..., description="Type of extraction")
    default: Optional[Any] = Field(None, description="Default value if extraction fails")


class DescriptorTarget(BaseModel):
    redis_key: str = Field(..., description="Redis key to store the data")
    data_type: RedisDataType = Field(..., description="Redis data structure type")
    field: Optional[str] = Field(None, description="Hash field name for HASH type")

    @field_validator("redis_key")
    @classmethod
    def validate_redis_key(cls, v: str) -> str:
        if not v.replace(":", "").replace("_", "").replace("-", "").isalnum():
            raise ValueError("Redis key must contain only alphanumeric characters, colons, underscores, and hyphens")
        return v


class Descriptor(BaseModel):
    id: str = Field(..., description="Unique identifier for the descriptor")
    source: DescriptorSource = Field(..., description="Data source configuration")
    extract: DescriptorExtract = Field(..., description="Data extraction configuration")
    target: DescriptorTarget = Field(..., description="Redis target configuration")
    ttl: int = Field(..., ge=60, le=86400, description="TTL in seconds (1 minute to 1 day)")
    enabled: bool = Field(True, description="Whether this descriptor is enabled")
    etag_header: Optional[str] = Field(None, description="HTTP header to check for ETag")
    timestamp_field: Optional[str] = Field(None, description="Field to check for timestamp changes")

    @field_validator("id")
    @classmethod
    def validate_id(cls, v: str) -> str:
        if not v.replace("_", "").replace("-", "").isalnum():
            raise ValueError("ID must contain only alphanumeric characters, underscores, and hyphens")
        return v


class JobState(BaseModel):
    id: str
    last_run: Optional[datetime] = None
    next_run: Optional[datetime] = None
    last_success: Optional[datetime] = None
    last_error: Optional[str] = None
    etag: Optional[str] = None
    timestamp: Optional[str] = None
    consecutive_failures: int = 0
    backoff_until: Optional[datetime] = None
    enabled: bool = True


class AgentMetrics(BaseModel):
    success_count: int = 0
    failure_count: int = 0
    total_latency: float = 0.0
    staleness_count: int = 0
    last_updated: datetime = Field(default_factory=datetime.utcnow)