"""
J.A.R.V.I.S. 2.0 Standalone Tools
Imports all tools to ensure they register themselves with registry.
"""
from .window_tool import handle_window_control
from .volume_tool import handle_volume_control
from .system_tool import handle_system_control
from .media_tool import handle_play_media, handle_control_media
from .vision_tool import handle_vision_interact
from .search_tool import handle_web_search, handle_web_fetch
from .screen_inspector import inspect_desktop_state
from .browser_tools import handle_browser_inspect, handle_browser_act, handle_browser_execute_batch
from .lms_tools import handle_run_rikkei_elearning
from .os_ops_tool import handle_fs_manage, handle_shell_execute
from .system_sovereignty_tool import (
    handle_network_tool,
    handle_process_governor,
    handle_service_and_startup,
    handle_storage_and_registry,
)
from jarvis.perception.file_ingestor import handle_parse_file, handle_read_clipboard
import jarvis.core.task_engine
import jarvis.core.dag_planner
import jarvis.core.memory
import jarvis.core.scheduler

__all__ = [
    "handle_window_control",
    "handle_volume_control",
    "handle_system_control",
    "handle_play_media",
    "handle_control_media",
    "handle_vision_interact",
    "handle_web_search",
    "handle_web_fetch",
    "inspect_desktop_state",
    "handle_browser_inspect",
    "handle_browser_act",
    "handle_browser_execute_batch",
    "handle_run_rikkei_elearning",
    "handle_parse_file",
    "handle_read_clipboard",
]
