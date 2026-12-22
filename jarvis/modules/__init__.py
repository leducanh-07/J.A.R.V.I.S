"""
J.A.R.V.I.S. 2.0 Academic & Advanced Subsystems
"""
from .meeting import meeting_monitor, MeetingMonitor
from .assignment_solver import solve_programming_assignment
from .voice_clone import speak_to_meeting

__all__ = [
    "meeting_monitor",
    "MeetingMonitor",
    "solve_programming_assignment",
    "speak_to_meeting",
]
