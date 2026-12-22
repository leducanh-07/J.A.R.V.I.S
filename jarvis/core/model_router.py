"""
J.A.R.V.I.S. 3.x VRAM-Aware Hybrid Model Router (Cycle 4)
Routes tasks across:
- Tier 0: Deterministic 0-VRAM Fast-Path
- Tier 1: Local jarvis:latest (qwen2.5:7b, default 100% private)
- Tier 2 (Opt-In): Pluggable VLM or Cloud Planner (Gemini / OpenAI-compatible) for GPU-busy
  or large-document planning when explicitly enabled via '/router hybrid' and API key configured.
"""
from __future__ import annotations

import base64
import logging
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Awaitable, Callable, Dict, Optional

import httpx
import ollama

logger = logging.getLogger("jarvis.core.model_router")

_SENSITIVE_PATTERN = re.compile(
    r"(?i)\b(?:password|secret|token|api[_-]?key|hkcu|hklm|registry|credential|\.env|reg\s+add)\b"
)


def _read_router_env() -> Dict[str, str]:
    cfg: Dict[str, str] = {}
    env_file = Path(".env")
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                cfg[k.strip()] = v.strip().strip('"').strip("'")
        except Exception:
            pass
    for key in (
        "JARVIS_ROUTER_MODE",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "CLOUD_LLM_URL",
        "CLOUD_LLM_API_KEY",
        "CLOUD_LLM_MODEL",
    ):
        val = os.getenv(key)
        if val is not None:
            cfg[key] = val.strip()
    return cfg


async def local_ollama_vlm_hook(prompt: str, screenshot_bytes: Optional[bytes] = None) -> str:
    """Optional on-demand local Ollama VLM adapter (auto-detects qwen2.5vl / llama3.2-vision / llava)."""
    host = os.getenv("OLLAMA_BASE_URL") or "http://127.0.0.1:11434"
    async with httpx.AsyncClient(timeout=2.0) as client:
        tags = (await client.get(f"{host}/api/tags")).json().get("models", [])
    names = [m.get("name", "") for m in tags]
    vlm_name = next((n for n in names if any(v in n.lower() for v in ("vl", "vision", "llava", "moondream"))), None)
    if not vlm_name:
        raise RuntimeError("No local Ollama VLM model installed.")

    msg = {"role": "user", "content": prompt}
    if screenshot_bytes:
        msg["images"] = [base64.b64encode(screenshot_bytes).decode("ascii")]
    resp = ollama.Client(host=host, timeout=25.0).chat(model=vlm_name, messages=[msg])
    return (resp.message.content or "").strip()


class ModelTier(str, Enum):
    FAST_PATH = "fast_path"
    LOCAL_LLM = "local_llm"
    ESCALATION_VLM = "escalation_vlm"
    CLOUD_PLANNER = "cloud_planner"


@dataclass
class RoutingDecision:
    tier: ModelTier
    model_name: str
    reason: str


EscalationHandler = Callable[[str, Optional[bytes]], Awaitable[str]]


class ModelRouter:
    """Balances RTX 3050 (6 GB VRAM) latency with optional Tier-2 Cloud Planning escalation."""

    def __init__(self, local_model: str = "jarvis:latest"):
        self.local_model = local_model
        self._escalation_handler: Optional[EscalationHandler] = None
        env_mode = (_read_router_env().get("JARVIS_ROUTER_MODE") or "local").lower()
        self._mode: str = env_mode if env_mode in {"local", "hybrid"} else "local"

    def get_mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> str:
        norm = (mode or "local").strip().lower()
        if norm in {"local", "hybrid"}:
            self._mode = norm
        return self._mode

    def has_cloud_credentials(self) -> bool:
        env = _read_router_env()
        return bool(env.get("GEMINI_API_KEY") or (env.get("CLOUD_LLM_URL") and env.get("CLOUD_LLM_API_KEY")))

    def is_sensitive_prompt(self, prompt: str) -> bool:
        return bool(_SENSITIVE_PATTERN.search(prompt or ""))

    def should_escalate_to_cloud(
        self,
        prompt: str,
        gpu_saturated: bool = False,
        has_large_doc: bool = False,
    ) -> bool:
        """Returns True only when hybrid mode is enabled, credentials exist, prompt is non-sensitive, and local is constrained."""
        if self._mode != "hybrid":
            return False
        if not self.has_cloud_credentials():
            return False
        if self.is_sensitive_prompt(prompt):
            return False
        return bool(gpu_saturated or has_large_doc or len(prompt or "") >= 600)

    def register_escalation_hook(self, handler: EscalationHandler) -> None:
        """Allows wiring an optional Vision / Frontier reasoning provider without hardcoding cloud deps."""
        self._escalation_handler = handler

    def can_escalate(self) -> bool:
        return self._escalation_handler is not None

    def select_tier(
        self,
        is_fast_path: bool = False,
        requires_canvas_vision: bool = False,
        gpu_saturated: bool = False,
        prompt: str = "",
        has_large_doc: bool = False,
    ) -> RoutingDecision:
        if is_fast_path:
            return RoutingDecision(ModelTier.FAST_PATH, "deterministic", "Explicit command fast-path")
        if requires_canvas_vision and self._escalation_handler is not None:
            return RoutingDecision(ModelTier.ESCALATION_VLM, "external_vlm", "Opaque canvas requires VLM escalation")
        if self.should_escalate_to_cloud(prompt, gpu_saturated=gpu_saturated, has_large_doc=has_large_doc):
            return RoutingDecision(ModelTier.CLOUD_PLANNER, "tier2_cloud", "Opt-in hybrid escalation for GPU/large context")
        if gpu_saturated:
            return RoutingDecision(ModelTier.LOCAL_LLM, self.local_model, "GPU saturated — guard active")
        return RoutingDecision(ModelTier.LOCAL_LLM, self.local_model, "Local compressed DOM/AXTree reasoning")

    async def escalate_visual_plan(self, prompt: str, screenshot_bytes: Optional[bytes] = None) -> Optional[str]:
        if not self._escalation_handler:
            return None
        try:
            return await self._escalation_handler(prompt, screenshot_bytes)
        except Exception as e:
            logger.warning(f"Escalation hook notice: {e}")
            return None

    async def call_cloud_planner(
        self,
        prompt: str,
        system_prompt: str = "You produce ultra-concise 3-5 line execution previews in English.",
    ) -> Optional[str]:
        """Calls configured Tier-2 Cloud Planner (Gemini REST or OpenAI-compatible) with strict 12s timeout."""
        if self.is_sensitive_prompt(prompt):
            return None
        env = _read_router_env()
        gemini_key = env.get("GEMINI_API_KEY", "")
        cloud_url = env.get("CLOUD_LLM_URL", "")
        cloud_key = env.get("CLOUD_LLM_API_KEY", "")

        try:
            async with httpx.AsyncClient(timeout=12.0) as client:
                if gemini_key:
                    model = env.get("GEMINI_MODEL") or "gemini-2.5-flash"
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    payload = {
                        "system_instruction": {"parts": [{"text": system_prompt}]},
                        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                    }
                    resp = await client.post(url, headers={"x-goog-api-key": gemini_key}, json=payload)
                    if resp.status_code == 200:
                        cands = resp.json().get("candidates") or []
                        if cands:
                            parts = cands[0].get("content", {}).get("parts") or []
                            txt = "".join(p.get("text", "") for p in parts).strip()
                            if txt:
                                return txt
                elif cloud_url and cloud_key:
                    model = env.get("CLOUD_LLM_MODEL") or "gpt-4o-mini"
                    resp = await client.post(
                        cloud_url,
                        headers={"Authorization": f"Bearer {cloud_key}"},
                        json={
                            "model": model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": prompt},
                            ],
                        },
                    )
                    if resp.status_code == 200:
                        choices = resp.json().get("choices") or []
                        if choices:
                            txt = (choices[0].get("message", {}).get("content") or "").strip()
                            if txt:
                                return txt
        except Exception as e:
            logger.debug(f"Cloud planner escalation fallback: {e}")
        return None

    async def call_cloud_multimodal(
        self,
        prompt: str,
        system_prompt: str,
        image_bytes: Optional[bytes] = None,
        timeout_sec: float = 25.0,
    ) -> Optional[str]:
        """Calls configured Tier-2 Cloud LLM (Gemini REST or OpenAI-compatible) with optional image input."""
        if self.is_sensitive_prompt(prompt):
            return None
        env = _read_router_env()
        gemini_key = env.get("GEMINI_API_KEY", "")
        cloud_url = env.get("CLOUD_LLM_URL", "")
        cloud_key = env.get("CLOUD_LLM_API_KEY", "")

        try:
            async with httpx.AsyncClient(timeout=timeout_sec) as client:
                if gemini_key:
                    model = env.get("GEMINI_MODEL") or "gemini-2.5-flash"
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                    user_parts = [{"text": prompt}]
                    if image_bytes:
                        user_parts.append(
                            {
                                "inline_data": {
                                    "mime_type": "image/png",
                                    "data": base64.b64encode(image_bytes).decode("ascii"),
                                }
                            }
                        )
                    payload = {
                        "system_instruction": {"parts": [{"text": system_prompt}]},
                        "contents": [{"role": "user", "parts": user_parts}],
                    }
                    resp = await client.post(url, headers={"x-goog-api-key": gemini_key}, json=payload)
                    if resp.status_code == 200:
                        cands = resp.json().get("candidates") or []
                        if cands:
                            parts = cands[0].get("content", {}).get("parts") or []
                            txt = "".join(p.get("text", "") for p in parts).strip()
                            if txt:
                                return txt
                elif cloud_url and cloud_key:
                    model = env.get("CLOUD_LLM_MODEL") or "gpt-4o-mini"
                    if image_bytes:
                        b64_img = base64.b64encode(image_bytes).decode("ascii")
                        user_content: object = [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{b64_img}"},
                            },
                        ]
                    else:
                        user_content = prompt
                    resp = await client.post(
                        cloud_url,
                        headers={"Authorization": f"Bearer {cloud_key}"},
                        json={
                            "model": model,
                            "messages": [
                                {"role": "system", "content": system_prompt},
                                {"role": "user", "content": user_content},
                            ],
                        },
                    )
                    if resp.status_code == 200:
                        choices = resp.json().get("choices") or []
                        if choices:
                            txt = (choices[0].get("message", {}).get("content") or "").strip()
                            if txt:
                                return txt
        except Exception as e:
            logger.debug(f"Cloud multimodal fallback: {e}")
        return None


model_router = ModelRouter()
