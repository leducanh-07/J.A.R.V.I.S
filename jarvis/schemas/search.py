from typing import Optional
from pydantic import BaseModel, Field


class WebSearchSchema(BaseModel):
    """Schema for querying real-time information, news, documentation, or facts from the live Internet."""
    query: str = Field(
        ...,
        description="Search query string or technical question to look up online (e.g. 'latest AI news', 'weather forecast Hanoi', 'gold price Vietnam today')."
    )
    max_results: int = Field(
        default=4,
        ge=1,
        le=6,
        description="Number of search summary snippets to retrieve (1 to 6)."
    )


class WebFetchSchema(BaseModel):
    """Schema for reading the clean text and figures from a specific webpage URL returned by web_search."""
    url: str = Field(
        ...,
        description="The full HTTP/HTTPS URL of the webpage to read for detailed facts or numbers."
    )
    max_chars: int = Field(
        default=3200,
        ge=500,
        le=6000,
        description="Maximum number of characters of extracted page text to return."
    )
