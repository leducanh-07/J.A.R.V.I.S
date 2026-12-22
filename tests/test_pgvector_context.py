"""
Verification Suite: PostgreSQL 18 + pgvector/NumPy + bge-m3 Semantic Context & Multi-Channel Continuity
"""
import sys
import asyncio
import logging
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from jarvis.core.kernel import AgentKernel, _translate_vietnamese_if_needed
from jarvis.core.memory import memory_manager, is_trivial_turn

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")


async def run_verification():
    print("============================================================")
    print("J.A.R.V.I.S. 2.0 - PGVECTOR & CONVERSATIONAL CONTEXT TEST")
    print("============================================================")

    assert memory_manager.use_postgres, "PostgreSQL backend must be active!"
    print(f"Backend: PostgreSQL 18 | Native pgvector={memory_manager.has_pgvector}")

    # 1. Verify Vietnamese personal query isn't hijacked to web_search
    q_personal = "Cho tôi biết bạn nhớ gì về lịch học AI và sở thích cà phê của tôi?"
    t_personal = _translate_vietnamese_if_needed(q_personal)
    assert not t_personal.startswith("Search online"), f"Greedy regex hijacked personal query: {t_personal}"
    print(f"[PASS] Non-greedy Vietnamese routing: '{q_personal}' -> '{t_personal}'")

    # 2. Verify trivial vs meaningful classification
    assert is_trivial_turn("set volume to 50", "control_volume", {"action": "set"}) is True
    assert is_trivial_turn("Tôi đang nâng cấp dự án JARVIS với pgvector", None, None) is False
    print("[PASS] Trivial command filtering verified.")

    # 3. Store temporary unique episodic context on 'voice' channel and test cross-session + cross-channel recall
    unique_topic = "Project Chronos uses Rust and WebGPU for fluid simulation at 120 FPS."
    row_id = memory_manager.log_interaction(
        user_input="Remember that Project Chronos uses Rust and WebGPU for fluid simulation at 120 FPS.",
        assistant_reply="Understood, sir. I have noted that Project Chronos relies on Rust and WebGPU for 120 FPS fluid simulation.",
        intent_detected="CHAT",
        latency_ms=420.0,
        channel="voice",
        is_trivial=False,
    )
    assert row_id is not None, "Failed to log interaction in PostgreSQL!"

    # Test semantic context retrieval directly (Vietnamese query -> English episode!)
    ctx = memory_manager.build_semantic_context("dự án mô phỏng chất lỏng dùng ngôn ngữ gì", mem_limit=4, chat_limit=3, exclude_recent_n=0)
    print(f"[PASS] Retrieved cross-lingual semantic context:\n{ctx}\n")
    assert "Chronos" in ctx or "Rust" in ctx, f"Expected semantic recall of Project Chronos, got:\n{ctx}"

    # 4. Restart simulation: fresh AgentKernel restores cross-channel history + runs LLM reply
    fresh_kernel = AgentKernel(model_name="jarvis:latest", load_history=True)
    assert len(fresh_kernel.history) > 0, "Fresh kernel did not hydrate recent history from PostgreSQL!"

    res = await fresh_kernel.execute(
        "Cho tôi biết lại lịch học AI ở trường và buổi sáng tôi thích uống gì?",
        channel="telegram",
    )
    print(f"[PASS] Cross-channel LLM reply (Telegram after Voice):\n{res.text_response}")
    assert res.status == "success"
    low_rep = res.text_response.lower()
    assert "hanoi" in low_rep or "tuesday" in low_rep or "9" in low_rep or "coffee" in low_rep, (
        f"Reply failed to recall stored context: {res.text_response}"
    )
    import re
    assert not re.search(r"[àáạảãâầấậẩẫăằắặẳẵèéẹẻẽêềếệểễìíịỉĩòóọỏõôồốộổỗơờớợởỡùúụủũưừứựửữỳýỵỷỹđ]", low_rep), (
        f"Reply leaked Vietnamese instead of British English: {res.text_response}"
    )

    # Clean up test synthetic rows so user's real DB stays tidy
    with memory_manager._get_pg_conn() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM interactions WHERE user_input LIKE '%Project Chronos%' OR user_input LIKE '%lịch học AI ở trường và buổi sáng%';")
        cur.execute("DELETE FROM user_memories WHERE memory_key IN ('ai_class_time', 'morning_drink');")
        conn.commit()

    print("\nALL PGVECTOR & CONTEXT VERIFICATION TESTS PASSED!")


if __name__ == "__main__":
    asyncio.run(run_verification())
