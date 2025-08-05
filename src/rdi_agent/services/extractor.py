import re
from typing import Any, Optional

import jmespath
import structlog
from jsonpath_ng import parse as jsonpath_parse
from lxml import etree, html

from ..models.descriptor import DescriptorExtract, ExtractionType

logger = structlog.get_logger()


class ExtractionError(Exception):
    """Exception raised when data extraction fails."""
    pass


class DataExtractor:
    """Service for extracting data from various sources using different methods."""

    def extract(self, data: Any, config: DescriptorExtract) -> Any:
        """
        Extract data using the specified configuration.
        
        Args:
            data: The source data to extract from
            config: Extraction configuration
            
        Returns:
            Extracted data or default value if extraction fails
        """
        try:
            if config.type == ExtractionType.JSONPATH:
                return self._extract_jsonpath(data, config.path)
            elif config.type == ExtractionType.JMESPATH:
                return self._extract_jmespath(data, config.path)
            elif config.type == ExtractionType.XPATH:
                return self._extract_xpath(data, config.path)
            elif config.type == ExtractionType.REGEX:
                return self._extract_regex(data, config.path)
            else:
                raise ExtractionError(f"Unsupported extraction type: {config.type}")
                
        except Exception as e:
            logger.warning(
                "Data extraction failed",
                extraction_type=config.type,
                path=config.path,
                error=str(e)
            )
            if config.default is not None:
                return config.default
            raise ExtractionError(f"Extraction failed: {str(e)}")

    def _extract_jsonpath(self, data: Any, path: str) -> Any:
        """Extract data using JSONPath."""
        try:
            parser = jsonpath_parse(path)
            matches = parser.find(data)
            
            if not matches:
                raise ExtractionError(f"No matches found for JSONPath: {path}")
            
            # Return single value if only one match, otherwise return list
            if len(matches) == 1:
                return matches[0].value
            else:
                return [match.value for match in matches]
                
        except Exception as e:
            raise ExtractionError(f"JSONPath extraction failed: {str(e)}")

    def _extract_jmespath(self, data: Any, path: str) -> Any:
        """Extract data using JMESPath."""
        try:
            result = jmespath.search(path, data)
            if result is None:
                raise ExtractionError(f"No matches found for JMESPath: {path}")
            return result
            
        except Exception as e:
            raise ExtractionError(f"JMESPath extraction failed: {str(e)}")

    def _extract_xpath(self, data: Any, path: str) -> Any:
        """Extract data using XPath."""
        try:
            # Convert data to string if it's not already
            if isinstance(data, dict):
                # For JSON data, we can't use XPath directly
                raise ExtractionError("XPath cannot be used on JSON data")
            
            data_str = str(data) if not isinstance(data, str) else data
            
            # Try to parse as HTML first, then as XML
            try:
                tree = html.fromstring(data_str)
            except Exception:
                try:
                    tree = etree.fromstring(data_str.encode('utf-8'))
                except Exception as e:
                    raise ExtractionError(f"Failed to parse data as HTML/XML: {str(e)}")
            
            # Execute XPath query
            results = tree.xpath(path)
            
            if not results:
                raise ExtractionError(f"No matches found for XPath: {path}")
            
            # Extract text content from elements
            extracted = []
            for result in results:
                if hasattr(result, 'text'):
                    extracted.append(result.text)
                elif isinstance(result, str):
                    extracted.append(result)
                else:
                    extracted.append(str(result))
            
            # Return single value if only one match, otherwise return list
            return extracted[0] if len(extracted) == 1 else extracted
            
        except Exception as e:
            raise ExtractionError(f"XPath extraction failed: {str(e)}")

    def _extract_regex(self, data: Any, pattern: str) -> Any:
        """Extract data using regular expressions."""
        try:
            # Convert data to string if it's not already
            data_str = str(data) if not isinstance(data, str) else data
            
            # Compile and execute regex
            regex = re.compile(pattern, re.MULTILINE | re.DOTALL)
            matches = regex.findall(data_str)
            
            if not matches:
                raise ExtractionError(f"No matches found for regex: {pattern}")
            
            # Return single value if only one match, otherwise return list
            if len(matches) == 1:
                # If the match is a tuple (multiple groups), return the tuple
                # Otherwise return the single match
                return matches[0]
            else:
                return matches
                
        except Exception as e:
            raise ExtractionError(f"Regex extraction failed: {str(e)}")

    def validate_extraction_config(self, config: DescriptorExtract) -> None:
        """Validate extraction configuration."""
        if not config.path:
            raise ValueError("Extraction path cannot be empty")
        
        # Basic validation for different extraction types
        if config.type == ExtractionType.REGEX:
            try:
                re.compile(config.path)
            except re.error as e:
                raise ValueError(f"Invalid regex pattern: {str(e)}")
        
        # Could add more validation for JSONPath, JMESPath, XPath patterns here