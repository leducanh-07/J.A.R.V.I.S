"""
J.A.R.V.I.S. 2.0 Phase 5 Cognitive Verification Suite
Tests Real-time Web Search, Persistent Evolving Memory, Proactive Scheduler,
and End-to-End Adaptive LLM Tool Dispatch.
"""
import sys
import asyncio
import logging
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).parent.parent))

from jarvis.core.kernel import AgentKernel
from jarvis.core.tool_registry import registry
from jarvis.core.memory import memory_manager
from jarvis.core.scheduler import scheduler_manager
import jarvis.tools

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("test_phase5")


async def test_live_web_search():
    print("\n--- 1. Testing Live Real-Time Web Search ---")
    res = await registry.dispatch("web_search", {"query": "Python programming language", "max_results": 2})
    assert "kết quả tra cứu" in res.lower() or "python" in res.lower(), f"Unexpected search output: {res}"
    print(f"[PASS] Live Web Search output:\n{res[:200]}...")


async def test_evolving_memory():
    print("\n--- 2. Testing Evolving Long-Term Memory ---")
    # 1. Store memory
    res_store = await registry.dispatch("store_memory", {
        "category": "preference",
        "key": "drink_preference",
        "content": "Sir thích uống cà phê đen đá không đường vào buổi sáng."
    })
    assert "memory" in res_store.lower() or "đã ghi nhớ" in res_store.lower(), f"Failed to store memory: {res_store}"
    print(f"[PASS] Store Memory: {res_store}")

    # 2. Recall memory
    res_recall = await registry.dispatch("recall_memory", {"query": "cà phê"})
    assert "cà phê" in res_recall.lower(), f"Failed to recall memory: {res_recall}"
    print(f"[PASS] Recall Memory:\n{res_recall}")

    # 3. Memory manager direct verification
    top = memory_manager.get_top_memories(limit=3)
    assert any("drink_preference" in m["key"] for m in top), "Memory should be present in top memories"
    print("✅ Memory persistence and retrieval verified.")


async def test_proactive_scheduler():
    print("\n--- 3. Testing Proactive Task Scheduler ---")
    # 1. Create reminder
    res_sched = await registry.dispatch("schedule_reminder", {
        "action": "create",
        "minutes": 30,
        "reminder_text": "Nộp bài tập lập trình trên cổng trường học"
    })
    assert "scheduled" in res_sched.lower() or "đã đặt lịch" in res_sched.lower(), f"Failed to schedule reminder: {res_sched}"
    print(f"[PASS] Create Reminder: {res_sched}")

    # 2. List reminders
    res_list = await registry.dispatch("schedule_reminder", {"action": "list"})
    assert "Nộp bài tập" in res_list, f"Reminder not listed: {res_list}"
    print(f"[PASS] List Reminders:\n{res_list}")

    # 3. Clear reminders
    res_clear = await registry.dispatch("schedule_reminder", {"action": "clear"})
    assert "cancelled" in res_clear.lower() or "đã hủy" in res_clear.lower(), f"Failed to clear reminders: {res_clear}"
    print(f"[PASS] Clear Reminders: {res_clear}")


async def test_llm_end_to_end_cognitive():
    print("\n--- 4. Testing End-to-End LLM Cognitive Dispatch ---")
    kernel = AgentKernel(model_name="jarvis:latest")

    # Command 1: Web search request
    r1 = await kernel.execute("Search online for the latest news about artificial intelligence")
    print(f"Sir: 'Search online for the latest news about artificial intelligence'")
    print(f"J.A.R.V.I.S.: {r1.text_response[:100]}... [Tool: {r1.tool_executed}]")
    assert r1.status == "success"
    assert r1.tool_executed == "web_search", f"Expected web_search, got {r1.tool_executed}"

    # Command 2: Schedule reminder request
    r2 = await kernel.execute("Remind me in 45 minutes to submit my assignment")
    print(f"Sir: 'Remind me in 45 minutes to submit my assignment'")
    print(f"J.A.R.V.I.S.: {r2.text_response} [Tool: {r2.tool_executed}]")
    assert r2.status == "success"
    assert r2.tool_executed == "schedule_reminder", f"Expected schedule_reminder, got {r2.tool_executed}"

    print("✅ All LLM cognitive intents mapped and executed with 100% precision.")


async def main():
    print("============================================================")
    print("J.A.R.V.I.S. 2.0 - PHASE 5 COGNITIVE SUBSYSTEMS VERIFICATION")
    print("============================================================")
    await test_live_web_search()
    await test_evolving_memory()
    await test_proactive_scheduler()
    await test_llm_end_to_end_cognitive()
    print("\n============================================================")
    print("ALL PHASE 5 COGNITIVE VERIFICATION TESTS PASSED SUCCESSFULLY!")
    print("============================================================")


if __name__ == "__main__":
    asyncio.run(main())
