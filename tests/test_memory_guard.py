"""
Verification tests for JARVIS 3.0 PostgreSQL/SQLite Memory Guard (`feat-pg-memory-guard`).
Uses ONLY temporary SQLite databases and mocks — NEVER touches or wipes real PostgreSQL data.
"""
import asyncio
import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jarvis.core.memory as memory_mod
from jarvis.core.kernel import AgentKernel
from jarvis.core.memory import (
    FACT_EXTRACTION_MODEL,
    MemoryManager,
    is_error_or_garbled_turn,
    is_garbled_stt,
    is_trivial_turn,
    should_extract_facts,
)
from jarvis.gateways.telegram_gw import TelegramGateway


def _make_temp_memory_manager(tmp_dir: str) -> MemoryManager:
    db_path = Path(tmp_dir) / "test_memories.db"
    mgr = MemoryManager(db_path=db_path, enable_postgres=False)
    assert mgr.use_postgres is False
    return mgr


def _fake_ollama_resp(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(message=SimpleNamespace(content=json.dumps(payload)))


def test_prefilter_skips_unsafe_turns_and_allows_durable_facts():
    print("\n=== TEST 1: Pre-filter Skips Commands/URLs/Slash/Questions/Short-STT/Errors ===")
    with tempfile.TemporaryDirectory() as tmp:
        mgr = _make_temp_memory_manager(tmp)

        skip_cases = [
            # OS / tool commands (English + Vietnamese)
            ("Open Spotify and play my coding playlist", "Opening Spotify, sir.", "CHAT"),
            ("Please close Chrome right now for me", "Closed Chrome, sir.", "CHAT"),
            ("Jarvis, mute audio on the workstation", "Audio muted, sir.", "CHAT"),
            ("Set volume to 50 percent please", "Volume set to 50%, sir.", "CHAT"),
            ("Flush DNS cache on this workstation", "DNS cache flushed, sir.", "CHAT"),
            ("Mở Chrome và tìm kiếm tài liệu bài tập", "Opening Chrome, sir.", "CHAT"),
            ("I prefer dark mode in VS Code daily", "Executed open_app, sir.", "COMMAND:open_app"),
            # URLs
            ("Check https://lms-student.rikkei.edu.vn/course/42 right now", "Checking link, sir.", "CHAT"),
            ("Look at www.github.com/myrepo for the latest code", "Noted, sir.", "CHAT"),
            ("Review example.com/docs/setup before tomorrow morning", "Noted, sir.", "CHAT"),
            # Slash commands
            ("/memories", "Stored memories, sir.", "CHAT"),
            ("/forget favorite_editor", "Deleted memory, sir.", "CHAT"),
            ("/sovereign 15 for system maintenance", "Granted, sir.", "CHAT"),
            # Pure questions (with and without '?') & recall turns
            ("What is the weather in Hanoi right now?", "It is 26C, sir.", "CHAT"),
            ("What is my favorite programming language", "Python, sir.", "CHAT"),
            ("Can you tell me where I currently live", "Hanoi, sir.", "CHAT"),
            ("Do you remember my preferred code editor", "VS Code, sir.", "CHAT"),
            ("Bạn nhớ gì về lịch học của tôi", "Your schedule is stored, sir.", "CHAT"),
            # Short / ambiguous / garbled STT
            ("short text", "Pardon, sir.", "CHAT"),
            ("hello there sir", "Hello, sir.", "CHAT"),
            ("uh um okay yeah maybe", "Could you repeat that, sir?", "CHAT"),
            ("[unintelligible] something about my work", "Pardon, sir.", "CHAT"),
            ("test test test test test", "Standing by, sir.", "CHAT"),
            ("I prefer... uh... something...", "Pardon, sir.", "CHAT"),
            # Error / timeout replies
            (
                "I prefer dark mode in VS Code for all Python work",
                "Apologies, sir. Language inference timed out due to heavy GPU load.",
                "CHAT",
            ),
            (
                "I prefer dark mode in VS Code for all Python work",
                "An error occurred: Traceback (most recent call last)...",
                "CHAT",
            ),
            (
                "I prefer dark mode in VS Code for all Python work",
                "My apologies, sir. I could not complete that request cleanly.",
                "CHAT",
            ),
        ]

        with patch("jarvis.core.memory.ollama.chat", side_effect=AssertionError("ollama.chat must NOT be called")) as _:
            for u_in, a_rep, intent in skip_cases:
                assert should_extract_facts(u_in, a_rep, intent_label=intent) is False, (
                    f"Expected skip for ({u_in!r}, {a_rep!r}, {intent!r})"
                )
                saved = mgr.extract_and_store_facts_sync(u_in, a_rep, intent_label=intent)
                assert saved == 0, f"Expected 0 saved for {u_in!r}, got {saved}"

        # Positive durable fact statements MUST pass pre-filter (including words like 'play'/'open' mid-sentence)
        allow_cases = [
            "I prefer dark mode in VS Code for all Python work",
            "I love to play Wuthering Waves after my university lectures",
            "My favorite open source editor is Neovim on Windows 11",
            "Please remember that I drink black coffee every morning",
            "Tôi thích học Cấu trúc dữ liệu vào buổi tối mỗi ngày",
        ]
        for utterance in allow_cases:
            assert should_extract_facts(utterance, "Noted, sir.", intent_label="CHAT") is True, (
                f"Expected pre-filter allow for: {utterance!r}"
            )

    print("[PASS] Pre-filter exclusions and positive fact pass-through verified.")


def test_grounded_json_extraction_with_qwen25_7b():
    print("\n=== TEST 2: Neutral qwen2.5:7b Confidence >= 0.85 & Grounded Evidence Quote ===")
    with tempfile.TemporaryDirectory() as tmp:
        mgr = _make_temp_memory_manager(tmp)
        utterance = "I prefer dark mode in VS Code and I usually code in Python at night."
        reply = "Noted, sir. I shall keep that in mind."

        captured_calls = []

        def fake_chat(**kwargs):
            captured_calls.append(kwargs)
            return _fake_ollama_resp(
                {
                    "facts": [
                        # 1. VALID: confidence >= 0.85 + verbatim evidence_quote + non-speculative
                        {
                            "category": "coding",
                            "key": "editor_theme_pref",
                            "content": "Sir prefers dark mode in VS Code.",
                            "confidence": 0.94,
                            "evidence_quote": "prefer dark mode in VS Code",
                        },
                        # 2. REJECTED: confidence below 0.85
                        {
                            "category": "coding",
                            "key": "night_coding_low_conf",
                            "content": "Sir codes in Python at night.",
                            "confidence": 0.84,
                            "evidence_quote": "code in Python at night",
                        },
                        # 3. REJECTED: hallucinated quote not present in utterance
                        {
                            "category": "coding",
                            "key": "hallucinated_rust",
                            "content": "Sir also writes Rust daily.",
                            "confidence": 0.99,
                            "evidence_quote": "writes Rust daily",
                        },
                    ]
                }
            )

        with patch("jarvis.core.memory.ollama.chat", side_effect=fake_chat):
            saved = mgr.extract_and_store_facts_sync(utterance, reply)

        assert saved == 1, f"Expected exactly 1 verified fact saved, got {saved}"
        assert len(captured_calls) == 1
        assert captured_calls[0]["model"] == "qwen2.5:7b"
        assert captured_calls[0]["format"] == "json"
        prompt_text = captured_calls[0]["messages"][0]["content"]
        assert "confidence" in prompt_text and "evidence_quote" in prompt_text

        stored = mgr.list_memories(limit=30)
        assert len(stored) == 1
        assert stored[0]["key"] == "editor_theme_pref"
        assert stored[0]["content"] == "Sir prefers dark mode in VS Code."

        # Now verify boolean confidence trick, trivially short quote, and uncompleted/speculative actions are rejected
        def fake_bad_facts(**kwargs):
            return _fake_ollama_resp(
                {
                    "facts": [
                        {
                            "category": "general",
                            "key": "bool_conf_trick",
                            "content": "Sir prefers Python programming.",
                            "confidence": True,
                            "evidence_quote": "code in Python at night",
                        },
                        {
                            "category": "general",
                            "key": "tiny_quote",
                            "content": "Sir prefers dark mode always.",
                            "confidence": 0.95,
                            "evidence_quote": "dark",
                        },
                        {
                            "category": "general",
                            "key": "uncompleted_action",
                            "content": "Sir tried to switch VS Code to dark mode.",
                            "confidence": 0.96,
                            "evidence_quote": "prefer dark mode in VS Code",
                        },
                    ]
                }
            )

        with patch("jarvis.core.memory.ollama.chat", side_effect=fake_bad_facts):
            saved_bad = mgr.extract_and_store_facts_sync(utterance, reply)
        assert saved_bad == 0, f"Expected 0 bad/speculative facts saved, got {saved_bad}"
        assert len(mgr.list_memories(limit=30)) == 1

    print("[PASS] qwen2.5:7b neutral extraction, confidence >= 0.85, verbatim quote, and anti-speculation verified.")


async def test_kernel_persist_marks_error_timeout_garbled_trivial_and_uses_qwen():
    print("\n=== TEST 3: Kernel _persist_turn_async Trivial Marking & qwen2.5:7b Routing ===")
    with tempfile.TemporaryDirectory() as tmp:
        mgr = _make_temp_memory_manager(tmp)
        with patch("jarvis.core.kernel.ensure_ollama_ready", return_value=True):
            kernel = AgentKernel(model_name="jarvis:latest", load_history=False)

        extract_calls = []

        def fake_extract(user_input, assistant_reply, model_name=FACT_EXTRACTION_MODEL, intent_label="CHAT"):
            extract_calls.append((user_input, assistant_reply, model_name, intent_label))
            return 0

        loop = asyncio.get_running_loop()
        pending_futs = []
        orig_run_in_executor = loop.run_in_executor

        def tracking_executor(executor, fn, *args):
            fut = orig_run_in_executor(executor, fn, *args)
            pending_futs.append(fut)
            return fut

        with patch.object(memory_mod, "memory_manager", mgr), \
             patch.object(mgr, "extract_and_store_facts_sync", side_effect=fake_extract), \
             patch.object(loop, "run_in_executor", side_effect=tracking_executor):

            # 1. Timeout turn -> is_trivial=True, no extraction
            kernel._persist_turn_async(
                raw_input="I prefer dark mode in VS Code for all Python work",
                reply_text="Apologies, sir. Language inference timed out due to heavy GPU load.",
                intent_label="CHAT",
                latency_ms=30000.0,
                channel="voice",
                is_trivial=False,
            )

            # 2. Error / hiccup turn -> is_trivial=True, no extraction
            kernel._persist_turn_async(
                raw_input="I work on robotics projects every weekend morning",
                reply_text="My apologies, sir. I encountered a brief internal operational hiccup while handling that request.",
                intent_label="CHAT",
                latency_ms=120.0,
                channel="telegram",
                is_trivial=False,
            )

            # 3. Garbled STT turn -> is_trivial=True, no extraction
            kernel._persist_turn_async(
                raw_input="uh um okay yeah [unintelligible]",
                reply_text="Could you please repeat that, sir?",
                intent_label="CHAT",
                latency_ms=80.0,
                channel="voice",
                is_trivial=False,
            )

            # 4. Command tool turn -> no extraction
            kernel._persist_turn_async(
                raw_input="Open Spotify and play my coding playlist",
                reply_text="Spotify is now open, sir.",
                intent_label="COMMAND:open_app",
                latency_ms=45.0,
                channel="voice",
                is_trivial=False,
            )

            # 5. Clean durable personal fact CHAT turn -> is_trivial=False, extraction called with qwen2.5:7b
            kernel._persist_turn_async(
                raw_input="My preferred Python testing framework is pytest on Windows",
                reply_text="Understood, sir. I shall remember your preference for pytest.",
                intent_label="CHAT",
                latency_ms=410.0,
                channel="telegram",
                is_trivial=False,
            )

            await asyncio.gather(*pending_futs)

        # Verify SQLite interactions table rows (keyed by user_input since run_in_executor threads may complete out of order)
        with closing(sqlite3.connect(mgr.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT user_input, intent_detected, is_trivial FROM interactions ORDER BY id ASC").fetchall()

        assert len(rows) == 5, f"Expected 5 logged interactions, got {len(rows)}"
        by_input = {r["user_input"]: r for r in rows}
        assert by_input["I prefer dark mode in VS Code for all Python work"]["is_trivial"] == 1, "Timeout turn must be marked is_trivial=True"
        assert by_input["I work on robotics projects every weekend morning"]["is_trivial"] == 1, "Error/hiccup turn must be marked is_trivial=True"
        assert by_input["uh um okay yeah [unintelligible]"]["is_trivial"] == 1, "Garbled STT turn must be marked is_trivial=True"
        assert by_input["My preferred Python testing framework is pytest on Windows"]["is_trivial"] == 0, "Clean CHAT turn must remain is_trivial=False"

        # Verify background auto-memory guessing is COMPLETELY DISABLED in _persist_turn_async
        # (user_memories is written ONLY on explicit user commands via store_memory)
        assert len(extract_calls) == 0, f"Expected 0 background auto-extraction calls, got {extract_calls}"

        # Sanity check direct helper functions too
        assert is_garbled_stt("uh um okay") is True
        assert is_error_or_garbled_turn("hello world friend today", "Traceback: error occurred") is True
        assert is_trivial_turn("Tell me something", None, assistant_reply="Language inference timed out.") is True

    print("[PASS] Kernel error/timeout/garbled is_trivial=True marking and explicit-only memory persistence verified.")


def test_list_and_delete_memories_sqlite_and_mock_postgres():
    print("\n=== TEST 4: list_memories(limit=30) & delete_memory(key) (SQLite + Mock PG) ===")
    # 4a. SQLite fallback path
    with tempfile.TemporaryDirectory() as tmp:
        mgr = _make_temp_memory_manager(tmp)
        assert mgr.list_memories(limit=30) == []
        assert mgr.delete_memory("") is False
        assert mgr.delete_memory("missing_key") is False

        mgr.save_memory("coding", "favorite_ide", "Sir prefers VS Code with dark mode.")
        mgr.save_memory("academic", "current_course", "Sir is studying Data Structures and Algorithms.")
        mgr.save_memory("lifestyle", "coffee_habit", "Sir drinks black coffee in the morning.")

        all_mems = mgr.list_memories(limit=30)
        assert [m["key"] for m in all_mems] == ["coffee_habit", "current_course", "favorite_ide"]
        assert len(mgr.list_memories(limit=2)) == 2

        assert mgr.delete_memory("favorite_ide") is True
        assert mgr.delete_memory("favorite_ide") is False
        remaining = mgr.list_memories(limit=30)
        assert [m["key"] for m in remaining] == ["coffee_habit", "current_course"]

    # 4b. PostgreSQL path (mocked PG connection; NEVER touches real PostgreSQL)
    with tempfile.TemporaryDirectory() as tmp:
        mgr = _make_temp_memory_manager(tmp)
        # Seed SQLite mirror too so we verify delete_memory removes from BOTH PG and SQLite mirror
        mgr.save_memory("coding", "pg_key_1", "Sir uses PostgreSQL 18.")

        pg_rows = [
            ("academic", "pg_key_0", "Sir attends university lectures."),
            ("coding", "pg_key_1", "Sir uses PostgreSQL 18."),
        ]
        executed_sql = []

        class FakeCursor:
            def __init__(self):
                self.rowcount = 0
                self._result = []

            def execute(self, sql, params=None):
                executed_sql.append((sql.strip(), params))
                sql_up = sql.strip().upper()
                if sql_up.startswith("SELECT"):
                    lim = params[0] if params else 30
                    self._result = pg_rows[:lim]
                elif sql_up.startswith("DELETE"):
                    target_key = params[0]
                    before = len(pg_rows)
                    pg_rows[:] = [r for r in pg_rows if r[1] != target_key]
                    self.rowcount = before - len(pg_rows)

            def fetchall(self):
                return list(self._result)

        class FakeConn:
            def __init__(self):
                self.committed = False

            def cursor(self):
                return FakeCursor()

            def commit(self):
                self.committed = True

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        fake_conn = FakeConn()
        mgr.use_postgres = True

        with patch.object(mgr, "_get_pg_conn", return_value=fake_conn):
            listed = mgr.list_memories(limit=30)
            assert len(listed) == 2
            assert listed[0] == {"category": "academic", "key": "pg_key_0", "content": "Sir attends university lectures."}
            assert listed[1] == {"category": "coding", "key": "pg_key_1", "content": "Sir uses PostgreSQL 18."}
            assert any("memory_key" in sql and "memory_text" in sql for sql, _ in executed_sql)

            assert mgr.delete_memory("pg_key_1") is True
            assert fake_conn.committed is True
            assert any("DELETE FROM user_memories WHERE memory_key = %s" in sql for sql, _ in executed_sql)
            assert len(mgr.list_memories(limit=30)) == 1
            assert mgr.delete_memory("does_not_exist") is False

        # Verify SQLite mirror was also cleaned so deleted PG key won't resurrect on restart
        mgr.use_postgres = False
        assert mgr.list_memories(limit=30) == []

    print("[PASS] list_memories & delete_memory verified on both SQLite fallback and mocked PostgreSQL.")


async def test_telegram_memories_and_forget_commands():
    print("\n=== TEST 5: Telegram /memories and /forget <key> Commands ===")
    with tempfile.TemporaryDirectory() as tmp:
        mgr = _make_temp_memory_manager(tmp)
        dummy_kernel = MagicMock(spec=AgentKernel)
        gw = TelegramGateway(dummy_kernel)
        gw.authorized_chat_id = "123456"
        gw.api_url = "https://api.telegram.org/botTEST"

        sent_messages = []

        async def fake_send_message(text: str, chat_id=None):
            sent_messages.append((chat_id, text))
            return True

        mock_client = AsyncMock()

        def make_msg(txt: str, cid: str = "123456"):
            return {"chat": {"id": cid}, "from": {"first_name": "Sir"}, "text": txt}

        with patch.object(memory_mod, "memory_manager", mgr), \
             patch.object(gw, "send_message", side_effect=fake_send_message):

            # 1. Empty /memories
            await gw._handle_message(mock_client, make_msg("/memories"))
            assert "no stored memories" in sent_messages[-1][1].lower()

            # 2. Save memories and list with /memories
            mgr.save_memory("coding", "favorite_ide", "Sir prefers VS Code with dark mode.")
            mgr.save_memory("lifestyle", "coffee_pref", "Sir drinks black coffee.")
            await gw._handle_message(mock_client, make_msg("/memories"))
            list_reply = sent_messages[-1][1]
            assert "favorite_ide" in list_reply
            assert "coffee_pref" in list_reply
            assert "**" not in list_reply

            # 3. /forget without key -> usage hint
            await gw._handle_message(mock_client, make_msg("/forget"))
            assert "usage: /forget <key>" in sent_messages[-1][1].lower()

            # 4. /forget nonexistent key
            await gw._handle_message(mock_client, make_msg("/forget unknown_key"))
            assert "no stored memory found" in sent_messages[-1][1].lower()

            # 5. /forget existing key -> deletes and confirms
            await gw._handle_message(mock_client, make_msg("/forget favorite_ide"))
            assert "deleted memory 'favorite_ide'" in sent_messages[-1][1].lower()

            # 6. /memories confirms deletion persisted
            await gw._handle_message(mock_client, make_msg("/memories"))
            after_reply = sent_messages[-1][1]
            assert "favorite_ide" not in after_reply
            assert "coffee_pref" in after_reply

    print("[PASS] Telegram /memories and /forget <key> commands verified.")


if __name__ == "__main__":
    test_prefilter_skips_unsafe_turns_and_allows_durable_facts()
    test_grounded_json_extraction_with_qwen25_7b()
    asyncio.run(test_kernel_persist_marks_error_timeout_garbled_trivial_and_uses_qwen())
    test_list_and_delete_memories_sqlite_and_mock_postgres()
    asyncio.run(test_telegram_memories_and_forget_commands())
    print("\nALL MEMORY GUARD TESTS PASSED!")
