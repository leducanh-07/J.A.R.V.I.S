from typing import Literal, Optional
from pydantic import BaseModel, Field


class MemoryStoreSchema(BaseModel):
    """Schema for saving, updating, or learning facts, preferences, and personal details about Sir."""
    category: Literal["preference", "lifestyle", "coding", "academic", "schedule", "general"] = Field(
        default="general",
        description="Category of the memory to store (e.g. 'preference' for likes/dislikes, 'coding' for tech stack, 'schedule' for timetable)."
    )
    key: str = Field(
        ...,
        description="Concise topic identifier (e.g. 'favorite_genre', 'drink_preference', 'primary_ide', 'zoom_class_schedule')."
    )
    content: str = Field(
        ...,
        description="The detailed fact or preference to remember about Sir (e.g. 'Sir prefers dark roast black coffee', 'Sir codes mainly in Python and C++')."
    )


class MemoryRecallSchema(BaseModel):
    """Schema for recalling or querying stored long-term facts and memories about Sir."""
    query: str = Field(
        ...,
        description="Keyword or topic to search in long-term memory (e.g. 'music', 'coffee', 'schedule', 'code')."
    )
