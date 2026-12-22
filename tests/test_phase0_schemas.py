"""
Phase 0 Verification Harness: Pydantic Tool Schemas with Ollama Tool-Calling.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import ollama
from jarvis.schemas import (
    MediaPlaySchema,
    MediaControlSchema,
    WindowControlSchema,
    VolumeControlSchema,
    VisionInteractSchema,
    SystemControlSchema,
)


def pydantic_to_ollama_tool(name: str, model_cls):
    schema = model_cls.model_json_schema()
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": schema.get("description", ""),
            "parameters": {
                "type": "object",
                "properties": schema.get("properties", {}),
                "required": schema.get("required", []),
            },
        },
    }


ALL_TOOLS = [
    pydantic_to_ollama_tool("play_media", MediaPlaySchema),
    pydantic_to_ollama_tool("control_media", MediaControlSchema),
    pydantic_to_ollama_tool("control_window", WindowControlSchema),
    pydantic_to_ollama_tool("control_volume", VolumeControlSchema),
    pydantic_to_ollama_tool("interact_screen", VisionInteractSchema),
    pydantic_to_ollama_tool("system_control", SystemControlSchema),
]

TEST_CASES = [
    ("Play some Charlie Puth playlist on Spotify", "play_media"),
    ("Put on Starboy on Spotify", "play_media"),
    ("Search lofi hip hop beats on YouTube", "play_media"),
    ("Skip to the next song", "control_media"),
    ("Pause the music right now", "control_media"),
    ("Maximize Spotify window please", "control_window"),
    ("Minimize Chrome", "control_window"),
    ("Bring Discord to focus", "control_window"),
    ("Turn the volume to 80%", "control_volume"),
    ("Mute the computer", "control_volume"),
    ("Click on the green play button on screen", "interact_screen"),
    ("Scroll down a bit", "interact_screen"),
    ("Lock my workstation", "system_control"),
    ("Show system hardware specs", "system_control"),
    ("How are you doing today, Jarvis?", "CHAT"),
]


def run_tests():
    print("=" * 60)
    print("J.A.R.V.I.S. 2.0 - PHASE 0 SCHEMA VERIFICATION")
    print(f"Model: jarvis:latest | Total registered tools: {len(ALL_TOOLS)}")
    print("=" * 60)

    passed = 0
    total = len(TEST_CASES)

    for prompt, expected_tool in TEST_CASES:
        res = ollama.chat(
            model="jarvis:latest",
            messages=[{"role": "user", "content": prompt}],
            tools=ALL_TOOLS,
        )

        tool_calls = res.message.tool_calls or []
        if expected_tool == "CHAT":
            if not tool_calls and res.message.content:
                print(f"[PASS] \"{prompt}\" -> Chat Response: \"{res.message.content[:50]}...\"")
                passed += 1
            else:
                print(f"[FAIL] \"{prompt}\" -> Expected Chat, got tool call: {tool_calls}")
        else:
            if tool_calls and tool_calls[0].function.name == expected_tool:
                fn = tool_calls[0].function
                print(f"[PASS] \"{prompt}\" -> {fn.name}({fn.arguments})")
                passed += 1
            else:
                print(f"[FAIL] \"{prompt}\" -> Expected '{expected_tool}', got {tool_calls}")

    print("=" * 60)
    print(f"Result: {passed}/{total} Passed ({(passed/total)*100:.1f}%)")
    print("=" * 60)
    return passed == total


if __name__ == "__main__":
    run_tests()
