import json
from typing import Any, Dict, List, Optional, Union

import redis.asyncio as redis
import structlog

from ..models.descriptor import DescriptorTarget, RedisDataType

logger = structlog.get_logger()


class RedisWriterError(Exception):
    """Exception raised when Redis write operations fail."""
    pass


class RedisWriter:
    """Service for writing data to Redis with support for multiple data types."""

    def __init__(self, redis_client: redis.Redis):
        self.redis = redis_client

    async def write_data(
        self, 
        target: DescriptorTarget, 
        data: Any, 
        ttl: int,
        grace_factor: float = 1.1
    ) -> bool:
        """
        Write data to Redis according to the target configuration.
        
        Args:
            target: Target configuration specifying key, data type, etc.
            data: Data to write
            ttl: TTL in seconds
            grace_factor: Factor to multiply TTL for Redis expiry (default 1.1 = 10% grace)
            
        Returns:
            True if write was successful, False otherwise
        """
        try:
            redis_ttl = int(ttl * grace_factor)
            
            if target.data_type == RedisDataType.STRING:
                await self._write_string(target.redis_key, data, redis_ttl)
            elif target.data_type == RedisDataType.HASH:
                await self._write_hash(target.redis_key, target.field, data, redis_ttl)
            elif target.data_type == RedisDataType.LIST:
                await self._write_list(target.redis_key, data, redis_ttl)
            elif target.data_type == RedisDataType.SET:
                await self._write_set(target.redis_key, data, redis_ttl)
            elif target.data_type == RedisDataType.SORTED_SET:
                await self._write_sorted_set(target.redis_key, data, redis_ttl)
            elif target.data_type == RedisDataType.JSON:
                await self._write_json(target.redis_key, data, redis_ttl)
            else:
                raise RedisWriterError(f"Unsupported data type: {target.data_type}")
            
            logger.info(
                "Data written to Redis",
                key=target.redis_key,
                data_type=target.data_type,
                ttl=redis_ttl
            )
            return True
            
        except Exception as e:
            logger.error(
                "Failed to write data to Redis",
                key=target.redis_key,
                data_type=target.data_type,
                error=str(e)
            )
            raise RedisWriterError(f"Redis write failed: {str(e)}")

    async def _write_string(self, key: str, data: Any, ttl: int) -> None:
        """Write data as a Redis string."""
        value = json.dumps(data) if not isinstance(data, str) else data
        await self.redis.setex(key, ttl, value)

    async def _write_hash(self, key: str, field: Optional[str], data: Any, ttl: int) -> None:
        """Write data as a Redis hash."""
        if field:
            # Write to a specific field in the hash
            value = json.dumps(data) if not isinstance(data, str) else data
            await self.redis.hset(key, field, value)
        else:
            # Write entire data as hash (data must be a dict)
            if not isinstance(data, dict):
                raise RedisWriterError("Data must be a dictionary for hash operations without field")
            
            # Convert all values to strings
            hash_data = {k: json.dumps(v) if not isinstance(v, str) else v for k, v in data.items()}
            await self.redis.hset(key, mapping=hash_data)
        
        await self.redis.expire(key, ttl)

    async def _write_list(self, key: str, data: Any, ttl: int) -> None:
        """Write data as a Redis list."""
        # Clear existing list and add new data
        await self.redis.delete(key)
        
        if isinstance(data, list):
            if data:  # Only push if list is not empty
                # Convert all items to strings
                list_items = [json.dumps(item) if not isinstance(item, str) else item for item in data]
                await self.redis.lpush(key, *list_items)
        else:
            # Single item
            value = json.dumps(data) if not isinstance(data, str) else data
            await self.redis.lpush(key, value)
        
        await self.redis.expire(key, ttl)

    async def _write_set(self, key: str, data: Any, ttl: int) -> None:
        """Write data as a Redis set."""
        # Clear existing set and add new data
        await self.redis.delete(key)
        
        if isinstance(data, (list, set)):
            if data:  # Only add if collection is not empty
                # Convert all items to strings and ensure uniqueness
                set_items = list({json.dumps(item) if not isinstance(item, str) else item for item in data})
                await self.redis.sadd(key, *set_items)
        else:
            # Single item
            value = json.dumps(data) if not isinstance(data, str) else data
            await self.redis.sadd(key, value)
        
        await self.redis.expire(key, ttl)

    async def _write_sorted_set(self, key: str, data: Any, ttl: int) -> None:
        """Write data as a Redis sorted set."""
        # Clear existing sorted set and add new data
        await self.redis.delete(key)
        
        if isinstance(data, dict):
            # Data is a mapping of member -> score
            mapping = {}
            for member, score in data.items():
                member_str = json.dumps(member) if not isinstance(member, str) else member
                mapping[member_str] = float(score)
            
            if mapping:  # Only add if mapping is not empty
                await self.redis.zadd(key, mapping)
                
        elif isinstance(data, list):
            # Data is a list of items, use index as score
            mapping = {}
            for i, item in enumerate(data):
                member_str = json.dumps(item) if not isinstance(item, str) else item
                mapping[member_str] = float(i)
            
            if mapping:  # Only add if mapping is not empty
                await self.redis.zadd(key, mapping)
        else:
            # Single item with score 0
            value = json.dumps(data) if not isinstance(data, str) else data
            await self.redis.zadd(key, {value: 0.0})
        
        await self.redis.expire(key, ttl)

    async def _write_json(self, key: str, data: Any, ttl: int) -> None:
        """Write data as RedisJSON (requires RedisJSON module)."""
        try:
            # Try to use RedisJSON commands
            await self.redis.json().set(key, "$", data)
            await self.redis.expire(key, ttl)
        except Exception as e:
            # Fallback to regular string storage with JSON serialization
            logger.warning(
                "RedisJSON not available, falling back to string storage",
                key=key,
                error=str(e)
            )
            json_str = json.dumps(data)
            await self.redis.setex(key, ttl, json_str)

    async def key_exists(self, key: str) -> bool:
        """Check if a key exists in Redis."""
        return bool(await self.redis.exists(key))

    async def get_ttl(self, key: str) -> int:
        """Get the TTL of a key in Redis."""
        return await self.redis.ttl(key)

    async def delete_key(self, key: str) -> bool:
        """Delete a key from Redis."""
        return bool(await self.redis.delete(key))