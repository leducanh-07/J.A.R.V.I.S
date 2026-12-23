"""
J.A.R.V.I.S. 3.x Rikkei LMS E-Learning Pydantic Schemas
"""
from __future__ import annotations

from typing import Literal, Optional
from pydantic import BaseModel, Field, model_validator


class RikkeiELearningSchema(BaseModel):
    """Schema for autonomously completing Rikkei LMS E-Learning lessons (Video, Reading, Quiz)."""

    lesson_url: Optional[str] = Field(
        default=None,
        description="Direct URL to the starting lesson on lms-student.rikkei.edu.vn.",
    )
    course_name: Optional[str] = Field(
        default=None,
        description="Course name substring used to locate the course when lesson_url is omitted.",
    )
    session_number: Optional[int] = Field(
        default=None,
        ge=1,
        le=50,
        description="Target session number (Buổi X) when navigating by course_name.",
    )
    max_lessons: int = Field(
        default=6,
        ge=1,
        le=12,
        description="Maximum number of consecutive lessons to complete in one run.",
    )
    include_mindmap: bool = Field(
        default=False,
        description="Whether to include Mindmap items under Trước buổi học (default False).",
    )
    playback_speed: Literal["1x", "1.5x", "2x"] = Field(
        default="2x",
        description="Preferred YouTube playback speed for Stage 1 Video.",
    )
    allow_auto_submit: bool = Field(
        default=True,
        description="Full-Autonomy default True; set False when an explicit manual submit gate is requested.",
    )
    stop_on_last_quiz_attempt: bool = Field(
        default=False,
        description="Default False uses strict_audit + auto-submit; True stops before submitting when attempts_left <= 1.",
    )

    @model_validator(mode="after")
    def validate_target_specified(self) -> "RikkeiELearningSchema":
        has_url = bool(self.lesson_url and self.lesson_url.strip())
        has_course = bool(self.course_name and self.course_name.strip())
        if not has_url and not has_course:
            raise ValueError("At least one of 'lesson_url' or 'course_name' must be provided.")
        if has_url:
            self.lesson_url = self.lesson_url.strip()
        if has_course:
            self.course_name = self.course_name.strip()
        return self


class UniversalLMSSchema(BaseModel):
    """Schema for the Universal AXTree Cognitive LMS Agent (Rikkei LMS, PTTC1 Moodle, or any web LMS)."""

    url: str = Field(
        ...,
        description="Starting URL on any LMS (course page, lesson page, or Moodle dashboard).",
    )
    goal: str = Field(
        default="Complete all pending lessons and activities cleanly.",
        description="Plain-language study objective (e.g. 'học hết buổi 19', 'hoàn thành môn Lập trình web').",
    )
    max_items: int = Field(
        default=6,
        ge=1,
        le=30,
        description="Maximum number of lessons/activities to complete in one run.",
    )
    playback_speed: Literal["1x", "1.5x", "2x"] = Field(
        default="2x",
        description="Preferred playback speed for video stages.",
    )
    allow_auto_submit: bool = Field(
        default=True,
        description="Whether to auto-submit reading, forum, and quiz activities.",
    )
    skip_assignments: bool = Field(
        default=True,
        description="Skip major file-upload/homework assignments (mod_assign, BTVN) by default.",
    )
