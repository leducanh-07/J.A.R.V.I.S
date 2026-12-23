"""
J.A.R.V.I.S. 2.0 Tool Registry & Dispatcher
"""
import logging
from typing import Callable, Dict, Any, List, Type
from pydantic import BaseModel, ValidationError

logger = logging.getLogger("jarvis.tool_registry")


class RegisteredTool:
    def __init__(self, name: str, description: str, schema_cls: Type[BaseModel], handler: Callable):
        self.name = name
        self.description = description
        self.schema_cls = schema_cls
        self.handler = handler

    def to_ollama_dict(self) -> Dict[str, Any]:
        schema = self.schema_cls.model_json_schema()
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description or schema.get("description", ""),
                "parameters": {
                    "type": "object",
                    "properties": schema.get("properties", {}),
                    "required": schema.get("required", []),
                },
            },
        }

    async def execute(self, raw_args: Dict[str, Any]) -> Any:
        try:
            validated = self.schema_cls(**raw_args)
        except ValidationError as e:
            logger.error(f"Validation failed for tool '{self.name}': {e}")
            raise
        
        # Execute handler with validated Pydantic model
        import inspect
        if inspect.iscoroutinefunction(self.handler):
            return await self.handler(validated)
        else:
            return self.handler(validated)


class ToolRegistry:
    def __init__(self):
        self._tools: Dict[str, RegisteredTool] = {}

    def register(self, name: str, schema_cls: Type[BaseModel], description: str = ""):
        def decorator(handler: Callable):
            tool = RegisteredTool(
                name=name,
                description=description or schema_cls.__doc__ or "",
                schema_cls=schema_cls,
                handler=handler,
            )
            self._tools[name] = tool
            return handler
        return decorator

    _AUTONOMOUS_BROWSER_TOOLS = {
        "parse_file",
        "read_clipboard",
        "browser_inspect",
        "browser_act",
        "browser_execute_batch",
        "execute_autonomous_workflow",
        "run_multitask_dag",
        "run_rikkei_elearning",
        "run_universal_lms",
    }
    _OS_DEV_TOOLS = {"fs_manage", "shell_execute"}
    _MEDIA_AUDIO_TOOLS = {"play_media", "control_media", "control_volume"}
    _SYSTEM_SOVEREIGNTY_TOOLS = {
        "process_governor",
        "service_and_startup",
        "network_diagnose_and_fix",
        "storage_and_registry",
    }

    def get_ollama_tools(self, query: str = "", has_file: bool = False) -> List[Dict[str, Any]]:
        """
        Returns relevant Ollama tool schemas scoped to the request intent so prompt tokens
        remain safely inside small-VRAM context budgets (e.g. num_ctx=3072).
        """
        excluded_always = (
            self._AUTONOMOUS_BROWSER_TOOLS
            | self._OS_DEV_TOOLS
            | self._SYSTEM_SOVEREIGNTY_TOOLS
        )
        if not query and not has_file:
            return [t.to_ollama_dict() for name, t in self._tools.items() if name not in excluded_always]

        import re
        low = (query or "").lower()
        is_reminder_intent = bool(
            re.search(r"\b(?:remind\s+me|set\s+(?:a\s+)?reminder|schedule\s+(?:a\s+)?reminder|nhắc\s+(?:tôi|mình)|hẹn\s+giờ)\b", low)
        )
        wants_browser_or_file = has_file or (
            not is_reminder_intent
            and any(
                kw in low for kw in (
                    "chrome", "browser", "tab", "page", "lms", "mindmap", "xmind", ".pdf", ".docx", ".xlsx",
                    ".csv", "file", "upload", "clipboard", "form", "click", "fill", "draw", "submit", "dag",
                    "vẽ", "trang web", "trình duyệt", "tệp", "nộp", "điền", "[source_file:",
                    "rikkei", "pttc1", "moodle", "e-learning", "elearning", "học bài", "bài đọc", "trắc nghiệm", "lesson", "quiz",
                )
            )
        )
        wants_os_dev = any(
            kw in low for kw in (
                "folder", "directory", "downloads", "desktop", "organize", "zip", "unzip", "recycle",
                "grep", "glob", "git ", "pytest", "dotnet", "shell", "undo",
                "thư mục", "dọn", "sắp xếp", "nén", "hoàn tác",
            )
        )
        wants_sys_sovereignty = any(
            kw in low for kw in (
                "process", "hung", "not responding", "priority", "kill", "terminate", "standby",
                "ram", "vram", "discord", "app volume", "mixer", "service", "startup", "winget",
                "install", "port", "dns", "ping", "latency", "lag", "adapter", "cache", "dxcache",
                "temp", "bloat", "registry", "regedit", "hkcu", "hklm", "snapshot", "rollback",
                "power plan", "hibernate", "tiến trình", "treo", "dịch vụ", "cổng", "mạng",
                "bộ nhớ đệm", "âm lượng ứng dụng",
            )
        )
        if wants_browser_or_file or wants_os_dev or wants_sys_sovereignty:
            # Drop unrelated media/volume/browser schemas to preserve num_ctx=3072 headroom (<= 14 tools)
            drop = set(self._MEDIA_AUDIO_TOOLS)
            prioritized = set()
            if not wants_browser_or_file:
                drop |= self._AUTONOMOUS_BROWSER_TOOLS
            else:
                prioritized |= self._AUTONOMOUS_BROWSER_TOOLS
            if not wants_os_dev:
                drop |= self._OS_DEV_TOOLS
            else:
                prioritized |= self._OS_DEV_TOOLS
            if not wants_sys_sovereignty:
                drop |= self._SYSTEM_SOVEREIGNTY_TOOLS
            else:
                prioritized |= self._SYSTEM_SOVEREIGNTY_TOOLS
                drop |= {"interact_screen", "fetch_webpage", "browser_search"}
            primary = [t.to_ollama_dict() for name, t in self._tools.items() if name in prioritized and name not in drop]
            secondary = [t.to_ollama_dict() for name, t in self._tools.items() if name not in prioritized and name not in drop]
            return (primary + secondary)[:14]
        return [t.to_ollama_dict() for name, t in self._tools.items() if name not in excluded_always]

    async def dispatch(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        if tool_name not in self._tools:
            raise KeyError(f"Tool '{tool_name}' is not registered in Jarvis 2.0 registry.")
        return await self._tools[tool_name].execute(arguments)


# Global singleton instance
registry = ToolRegistry()
