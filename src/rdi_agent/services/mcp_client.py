import asyncio
from typing import Any, Dict, Optional

import httpx
import structlog
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..models.descriptor import DescriptorSource

logger = structlog.get_logger()


class MCPClientError(Exception):
    """Base exception for MCP client errors."""
    pass


class MCPRetryableError(MCPClientError):
    """Exception for retryable MCP errors."""
    pass


class MCPNonRetryableError(MCPClientError):
    """Exception for non-retryable MCP errors."""
    pass


class MCPClient:
    """Client for making calls to MCP-compatible tools."""

    def __init__(self, timeout: int = 30):
        self.timeout = timeout
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout),
            headers={"User-Agent": "RDI-Agent/1.0"}
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.client.aclose()

    @retry(
        retry=retry_if_exception_type(MCPRetryableError),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10)
    )
    async def call_tool(self, source: DescriptorSource) -> Dict[str, Any]:
        """
        Call an MCP tool with the given source configuration.
        
        Returns:
            Dict containing response data, status, headers, and etag
        """
        try:
            headers = {
                "Content-Type": "application/json",
                **(source.headers or {})
            }

            if source.method.value == "GET":
                response = await self.client.get(
                    str(source.endpoint),
                    params=source.params,
                    headers=headers,
                    timeout=source.timeout
                )
            else:  # POST
                response = await self.client.post(
                    str(source.endpoint),
                    json=source.body or source.params,
                    headers=headers,
                    timeout=source.timeout
                )

            # Handle different response status codes
            if response.status_code >= 500:
                raise MCPRetryableError(f"Server error {response.status_code}: {response.text}")
            elif response.status_code >= 400:
                raise MCPNonRetryableError(f"Client error {response.status_code}: {response.text}")

            # Try to parse JSON, fallback to text
            try:
                data = response.json()
            except Exception:
                data = response.text

            return {
                "data": data,
                "status": response.status_code,
                "headers": dict(response.headers),
                "etag": response.headers.get("etag") or response.headers.get("ETag")
            }

        except httpx.TimeoutException as e:
            logger.warning("MCP call timeout", tool=source.tool, endpoint=str(source.endpoint))
            raise MCPRetryableError(f"Timeout calling {source.tool}: {str(e)}")
        
        except httpx.NetworkError as e:
            logger.warning("MCP network error", tool=source.tool, endpoint=str(source.endpoint))
            raise MCPRetryableError(f"Network error calling {source.tool}: {str(e)}")
        
        except httpx.HTTPStatusError as e:
            if e.response.status_code >= 500:
                raise MCPRetryableError(f"Server error {e.response.status_code}")
            else:
                raise MCPNonRetryableError(f"Client error {e.response.status_code}")
        
        except Exception as e:
            logger.error("Unexpected MCP error", tool=source.tool, error=str(e))
            raise MCPNonRetryableError(f"Unexpected error calling {source.tool}: {str(e)}")

    def is_retryable_error(self, error: Exception) -> bool:
        """Check if an error is retryable."""
        return isinstance(error, MCPRetryableError)

    def is_4xx_error(self, error: Exception) -> bool:
        """Check if an error is a 4xx client error."""
        return isinstance(error, MCPNonRetryableError) and "Client error 4" in str(error)