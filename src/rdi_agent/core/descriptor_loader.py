import asyncio
import os
from pathlib import Path
from typing import Dict, List, Optional

import yaml
import structlog
from pydantic import ValidationError

from ..models.descriptor import Descriptor
from .config import settings

logger = structlog.get_logger()


class DescriptorLoader:
    """Service for loading and monitoring descriptor files."""

    def __init__(self, descriptors_path: str = None):
        self.descriptors_path = Path(descriptors_path or settings.descriptors_path)
        self.descriptors: Dict[str, Descriptor] = {}
        self.file_mtimes: Dict[str, float] = {}
        self._monitoring = False
        self._monitor_task: Optional[asyncio.Task] = None

    async def load_descriptors(self) -> Dict[str, Descriptor]:
        """Load all descriptor files from the configured path."""
        logger.info("Loading descriptors", path=str(self.descriptors_path))
        
        if not self.descriptors_path.exists():
            logger.warning("Descriptors path does not exist", path=str(self.descriptors_path))
            return {}

        descriptors = {}
        errors = []

        # Find all YAML files
        for file_path in self.descriptors_path.glob("**/*.yaml"):
            try:
                descriptor = await self._load_descriptor_file(file_path)
                if descriptor:
                    descriptors[descriptor.id] = descriptor
                    self.file_mtimes[str(file_path)] = file_path.stat().st_mtime
            except Exception as e:
                error_msg = f"Failed to load {file_path}: {str(e)}"
                errors.append(error_msg)
                logger.error("Failed to load descriptor file", file=str(file_path), error=str(e))

        # Also check for .yml files
        for file_path in self.descriptors_path.glob("**/*.yml"):
            try:
                descriptor = await self._load_descriptor_file(file_path)
                if descriptor:
                    descriptors[descriptor.id] = descriptor
                    self.file_mtimes[str(file_path)] = file_path.stat().st_mtime
            except Exception as e:
                error_msg = f"Failed to load {file_path}: {str(e)}"
                errors.append(error_msg)
                logger.error("Failed to load descriptor file", file=str(file_path), error=str(e))

        if errors:
            logger.warning("Some descriptor files failed to load", errors=errors)

        self.descriptors = descriptors
        logger.info("Descriptors loaded", count=len(descriptors))
        return descriptors

    async def _load_descriptor_file(self, file_path: Path) -> Optional[Descriptor]:
        """Load a single descriptor file."""
        try:
            with open(file_path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)

            if not data:
                logger.warning("Empty descriptor file", file=str(file_path))
                return None

            # Validate and create descriptor
            descriptor = Descriptor(**data)
            logger.debug("Loaded descriptor", file=str(file_path), id=descriptor.id)
            return descriptor

        except yaml.YAMLError as e:
            raise ValueError(f"Invalid YAML syntax: {str(e)}")
        except ValidationError as e:
            raise ValueError(f"Invalid descriptor format: {str(e)}")
        except Exception as e:
            raise ValueError(f"Unexpected error: {str(e)}")

    async def start_monitoring(self, callback) -> None:
        """Start monitoring descriptor files for changes."""
        if self._monitoring:
            return

        self._monitoring = True
        self._monitor_task = asyncio.create_task(self._monitor_loop(callback))
        logger.info("Started descriptor file monitoring")

    async def stop_monitoring(self) -> None:
        """Stop monitoring descriptor files."""
        if not self._monitoring:
            return

        self._monitoring = False
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
            self._monitor_task = None

        logger.info("Stopped descriptor file monitoring")

    async def _monitor_loop(self, callback) -> None:
        """Monitor descriptor files for changes."""
        try:
            while self._monitoring:
                await asyncio.sleep(settings.scan_interval)
                
                if await self._check_for_changes():
                    logger.info("Descriptor files changed, reloading")
                    new_descriptors = await self.load_descriptors()
                    await callback(new_descriptors)
                    
        except asyncio.CancelledError:
            logger.info("Descriptor monitoring cancelled")
        except Exception as e:
            logger.error("Error in descriptor monitoring loop", error=str(e))

    async def _check_for_changes(self) -> bool:
        """Check if any descriptor files have changed."""
        if not self.descriptors_path.exists():
            return False

        # Check existing files for modifications
        for file_path_str, old_mtime in self.file_mtimes.items():
            file_path = Path(file_path_str)
            if file_path.exists():
                current_mtime = file_path.stat().st_mtime
                if current_mtime != old_mtime:
                    return True
            else:
                # File was deleted
                return True

        # Check for new files
        current_files = set()
        for pattern in ["**/*.yaml", "**/*.yml"]:
            for file_path in self.descriptors_path.glob(pattern):
                current_files.add(str(file_path))

        if current_files != set(self.file_mtimes.keys()):
            return True

        return False

    def get_descriptor(self, descriptor_id: str) -> Optional[Descriptor]:
        """Get a specific descriptor by ID."""
        return self.descriptors.get(descriptor_id)

    def list_descriptors(self) -> List[Descriptor]:
        """Get all loaded descriptors."""
        return list(self.descriptors.values())

    def get_descriptor_count(self) -> int:
        """Get the number of loaded descriptors."""
        return len(self.descriptors)