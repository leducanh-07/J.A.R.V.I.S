from typing import Optional, Literal
from pydantic import BaseModel, Field


class ScheduleReminderSchema(BaseModel):
    """Schema for scheduling a proactive reminder or timer for Sir."""
    action: Literal["create", "list", "clear"] = Field(
        default="create",
        description="Scheduling action: 'create' schedules a new reminder; 'list' shows active reminders; 'clear' cancels all reminders."
    )
    minutes: Optional[int] = Field(
        default=None,
        ge=1,
        le=1440,
        description="Duration in minutes from now when the reminder should fire (required when action is 'create')."
    )
    reminder_text: Optional[str] = Field(
        default=None,
        description="The message to remind Sir about when the timer completes (e.g. 'Submit homework on LMS portal', 'Attend Machine Learning lecture')."
    )
