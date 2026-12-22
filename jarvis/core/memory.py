"""
J.A.R.V.I.S. 2.0 Evolving Semantic Memory Subsystem
Dual-tier memory backed by PostgreSQL 18 (+ pgvector HNSW when enabled, or vectorized
NumPy over DOUBLE PRECISION[] seamlessly) with automatic SQLite resilience fallback.

Tier 1 (Episodic Memory): Persists cross-channel conversations (Voice, Telegram, CLI) in
`interactions` with bge-m3 embeddings for meaningful dialogue turns.
Tier 2 (Semantic Facts): Stores distilled facts, habits, and preferences in `user_memories`
with hybrid keyword + vector retrieval and background fact extraction.
"""
import os
import re
import json
import sqlite3
import logging
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Optional, Any, Tuple

import numpy as np
import ollama

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except ImportError:
    HAS_PSYCOPG2 = False

try:
    from pgvector.psycopg2 import register_vector
    HAS_PGVECTOR_CLIENT = True
except ImportError:
    HAS_PGVECTOR_CLIENT = False

from jarvis.schemas.memory import MemoryStoreSchema, MemoryRecallSchema
from jarvis.core.tool_registry import registry

logger = logging.getLogger("jarvis.core.memory")

DB_PATH = Path("data/memories.db")
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
EMBED_DIM = 1024  # bge-m3 embedding vector dimension

# Tools considered trivial operational commands whose confirmations shouldn't pollute vector search
TRIVIAL_COMMAND_TOOLS = {
    "control_volume",
    "open_app",
    "control_media",
}


def _load_env_config() -> Dict[str, str]:
    """Loads database and model configuration from .env merged with process env."""
    cfg: Dict[str, str] = {}
    env_file = Path(".env")
    if env_file.is_file():
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    k, v = line.split("=", 1)
                    cfg[k.strip()] = v.strip().strip('"').strip("'")
        except Exception as e:
            logger.debug(f"Could not read .env: {e}")

    for key in ["DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASS", "EMBED_MODEL"]:
        if os.getenv(key):
            cfg[key] = os.getenv(key, "")
    return cfg


def is_trivial_turn(user_input: str, tool_executed: Optional[str], tool_args: Optional[Dict[str, Any]] = None) -> bool:
    """Determines whether a turn is a routine OS command rather than memorable dialogue."""
    if not tool_executed:
        return len(user_input.strip().split()) <= 1 and user_input.lower().strip() in {"ok", "okay", "thanks", "thank you", "hi", "hello"}
    if tool_executed in TRIVIAL_COMMAND_TOOLS:
        return True
    if tool_executed == "control_window":
        action = (tool_args or {}).get("action", "")
        return action != "list"
    if tool_executed == "system_control":
        action = (tool_args or {}).get("action", "")
        return action == "lock"
    if tool_executed == "interact_screen":
        action = (tool_args or {}).get("action", "")
        return action != "inspect"
    return False


class MemoryManager:
    """Manages PostgreSQL 18 (+ pgvector) semantic memory with automatic SQLite fallback."""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self.env = _load_env_config()
        self.embed_model = self.env.get("EMBED_MODEL") or "bge-m3"
        self.use_postgres = False
        self.has_pgvector = False

        self._init_sqlite()
        if HAS_PSYCOPG2:
            self._init_postgres()

        if self.use_postgres:
            self._migrate_sqlite_to_postgres()

    # ------------------------------------------------------------------
    # Embeddings (bge-m3 pinned to CPU/RAM to preserve 6GB RTX 3050 VRAM)
    # ------------------------------------------------------------------
    def embed_text(self, text: str) -> Optional[List[float]]:
        """Computes L2-normalized 1024-dim bilingual embedding via Ollama bge-m3 on CPU."""
        clean = (text or "").strip()
        if not clean:
            return None
        try:
            resp = ollama.embed(
                model=self.embed_model,
                input=clean[:2000],
                options={"num_gpu": 0},
                keep_alive="15m",
            )
            embs = resp.get("embeddings") if isinstance(resp, dict) else getattr(resp, "embeddings", None)
            if not embs:
                return None
            vec = np.asarray(embs[0], dtype=np.float32)
            norm = float(np.linalg.norm(vec))
            if norm > 0:
                vec = vec / norm
            return vec.tolist()
        except Exception as e:
            logger.debug(f"Embedding generation skipped ({self.embed_model}): {e}")
            return None

    # ------------------------------------------------------------------
    # SQLite Fallback Layer
    # ------------------------------------------------------------------
    def _get_sqlite_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_sqlite(self):
        with self._get_sqlite_conn() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS user_memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    key TEXT NOT NULL UNIQUE,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS interactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_input TEXT NOT NULL,
                    assistant_reply TEXT NOT NULL,
                    intent_detected TEXT DEFAULT 'CHAT',
                    channel TEXT DEFAULT 'system',
                    is_trivial INTEGER DEFAULT 0,
                    latency_ms REAL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_key ON user_memories(key);")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_memories_category ON user_memories(category);")

    # ------------------------------------------------------------------
    # PostgreSQL 18 + pgvector Layer
    # ------------------------------------------------------------------
    def _get_pg_conn(self):
        conn = psycopg2.connect(
            host=self.env.get("DB_HOST", "localhost"),
            port=int(self.env.get("DB_PORT", "5432")),
            dbname=self.env.get("DB_NAME", "jarvis_db"),
            user=self.env.get("DB_USER", "postgres"),
            password=self.env.get("DB_PASS", ""),
            connect_timeout=3,
        )
        if self.has_pgvector and HAS_PGVECTOR_CLIENT:
            register_vector(conn)
        return conn

    def _init_postgres(self):
        """Initializes PostgreSQL 18 tables, pgvector extension (if available), and HNSW indexes."""
        try:
            conn = psycopg2.connect(
                host=self.env.get("DB_HOST", "localhost"),
                port=int(self.env.get("DB_PORT", "5432")),
                dbname=self.env.get("DB_NAME", "jarvis_db"),
                user=self.env.get("DB_USER", "postgres"),
                password=self.env.get("DB_PASS", ""),
                connect_timeout=3,
            )
            conn.autocommit = True
            cur = conn.cursor()

            # Check if pgvector native C extension is installed in PostgreSQL 18
            cur.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'vector';")
            if cur.fetchone():
                try:
                    cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
                    self.has_pgvector = True
                    if HAS_PGVECTOR_CLIENT:
                        register_vector(conn)
                    logger.info("✅ Native pgvector extension enabled on PostgreSQL 18.")
                except Exception as ext_err:
                    logger.warning(f"Could not enable pgvector extension: {ext_err}")

            # Ensure base tables exist cleanly
            cur.execute("""
                CREATE TABLE IF NOT EXISTS user_memories (
                    id SERIAL PRIMARY KEY,
                    category VARCHAR(50) NOT NULL,
                    memory_key VARCHAR(255) NOT NULL,
                    memory_text TEXT NOT NULL,
                    frequency INT DEFAULT 1,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS interactions (
                    id SERIAL PRIMARY KEY,
                    user_input TEXT NOT NULL,
                    assistant_reply TEXT NOT NULL,
                    intent_detected VARCHAR(100),
                    latency_ms DOUBLE PRECISION,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)

            # Upgrade columns non-destructively while preserving all legacy v1 data
            cur.execute("ALTER TABLE user_memories ADD COLUMN IF NOT EXISTS created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP;")
            cur.execute("ALTER TABLE user_memories ADD COLUMN IF NOT EXISTS embedding_arr DOUBLE PRECISION[];")

            cur.execute("ALTER TABLE interactions ADD COLUMN IF NOT EXISTS channel VARCHAR(32) DEFAULT 'system';")
            cur.execute("ALTER TABLE interactions ADD COLUMN IF NOT EXISTS is_trivial BOOLEAN DEFAULT FALSE;")
            cur.execute("ALTER TABLE interactions ADD COLUMN IF NOT EXISTS summary TEXT;")
            cur.execute("ALTER TABLE interactions ADD COLUMN IF NOT EXISTS embedding_arr DOUBLE PRECISION[];")

            # Deduplicate memory_key if needed and enforce unique index for ON CONFLICT upserts
            cur.execute("""
                DELETE FROM user_memories a USING user_memories b
                WHERE a.id < b.id AND a.memory_key = b.memory_key;
            """)
            cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_user_memories_key_unique ON user_memories(memory_key);")

            # If native pgvector is available, attach VECTOR(1024) + HNSW indexes and auto-upgrade arrays
            if self.has_pgvector:
                cur.execute(f"ALTER TABLE user_memories ADD COLUMN IF NOT EXISTS embedding vector({EMBED_DIM});")
                cur.execute(f"ALTER TABLE interactions ADD COLUMN IF NOT EXISTS embedding vector({EMBED_DIM});")
                cur.execute(f"""
                    UPDATE user_memories SET embedding = embedding_arr::vector({EMBED_DIM})
                    WHERE embedding IS NULL AND embedding_arr IS NOT NULL;
                """)
                cur.execute(f"""
                    UPDATE interactions SET embedding = embedding_arr::vector({EMBED_DIM})
                    WHERE embedding IS NULL AND embedding_arr IS NOT NULL;
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_user_memories_hnsw
                    ON user_memories USING hnsw (embedding vector_cosine_ops);
                """)
                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_interactions_hnsw
                    ON interactions USING hnsw (embedding vector_cosine_ops);
                """)

            cur.close()
            conn.close()
            self.use_postgres = True
            mode = "pgvector HNSW" if self.has_pgvector else "PostgreSQL DOUBLE PRECISION[] + NumPy Cosine"
            logger.info(f"🐘 Connected to PostgreSQL 18 memory backend ({mode}).")
        except Exception as e:
            logger.warning(f"PostgreSQL unavailable ({e}); using SQLite fallback at {self.db_path}.")
            self.use_postgres = False

    def _migrate_sqlite_to_postgres(self):
        """Migrates any entries stored in SQLite fallback into PostgreSQL user_memories."""
        try:
            with self._get_sqlite_conn() as sconn:
                rows = sconn.execute("SELECT category, key, content FROM user_memories;").fetchall()
            if not rows:
                return
            with self._get_pg_conn() as pconn:
                cur = pconn.cursor()
                for r in rows:
                    cur.execute(
                        """
                        INSERT INTO user_memories (category, memory_key, memory_text, frequency, updated_at)
                        VALUES (%s, %s, %s, 1, CURRENT_TIMESTAMP)
                        ON CONFLICT (memory_key) DO NOTHING;
                        """,
                        (r["category"], r["key"], r["content"]),
                    )
                pconn.commit()
        except Exception as e:
            logger.debug(f"SQLite -> PG migration note: {e}")

    def backfill_embeddings(self, batch_limit: int = 50) -> Dict[str, int]:
        """Generates bge-m3 embeddings for existing PostgreSQL rows that lack vectors."""
        stats = {"user_memories": 0, "interactions": 0}
        if not self.use_postgres:
            return stats
        try:
            with self._get_pg_conn() as conn:
                cur = conn.cursor()
                vec_cond = "embedding IS NULL" if self.has_pgvector else "embedding_arr IS NULL"

                # 1. Backfill user_memories
                cur.execute(f"SELECT id, memory_key, memory_text FROM user_memories WHERE {vec_cond} LIMIT %s;", (batch_limit,))
                for row_id, m_key, m_text in cur.fetchall():
                    vec = self.embed_text(f"{m_key}: {m_text}")
                    if vec:
                        self._update_row_vector(cur, "user_memories", row_id, vec)
                        stats["user_memories"] += 1

                # 2. Backfill non-trivial interactions
                cur.execute(
                    f"""
                    SELECT id, user_input, assistant_reply, intent_detected
                    FROM interactions
                    WHERE {vec_cond} AND COALESCE(is_trivial, FALSE) = FALSE
                    ORDER BY id DESC LIMIT %s;
                    """,
                    (batch_limit,),
                )
                for row_id, u_in, a_rep, intent in cur.fetchall():
                    # Skip trivial legacy 1-word commands from old logs
                    if intent and intent.startswith("COMMAND:") and not any(k in intent for k in ["search", "inspect", "memory", "chat"]):
                        cur.execute("UPDATE interactions SET is_trivial = TRUE WHERE id = %s;", (row_id,))
                        continue
                    vec = self.embed_text(f"User: {u_in}\nJ.A.R.V.I.S.: {a_rep}")
                    if vec:
                        self._update_row_vector(cur, "interactions", row_id, vec)
                        stats["interactions"] += 1

                conn.commit()
        except Exception as e:
            logger.warning(f"Backfill embeddings note: {e}")
        return stats

    def _update_row_vector(self, cur, table: str, row_id: int, vec: List[float]):
        """Writes an embedding vector into the active vector column(s)."""
        if self.has_pgvector:
            cur.execute(
                f"UPDATE {table} SET embedding = %s, embedding_arr = %s WHERE id = %s;",
                (vec, vec, row_id),
            )
        else:
            cur.execute(f"UPDATE {table} SET embedding_arr = %s WHERE id = %s;", (vec, row_id))

    # ------------------------------------------------------------------
    # Semantic & Hybrid Search Helper
    # ------------------------------------------------------------------
    def _rank_candidates_numpy(
        self,
        query_vec: np.ndarray,
        rows: List[Tuple[Any, ...]],
        vec_index: int,
    ) -> List[Tuple[float, Tuple[Any, ...]]]:
        """Scores rows with unit-normalized vectors using vectorized NumPy cosine similarity."""
        valid = [r for r in rows if r[vec_index]]
        if not valid:
            return []
        mat = np.asarray([r[vec_index] for r in valid], dtype=np.float32)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        mat = mat / norms
        scores = mat @ query_vec
        ranked = sorted(zip(scores.tolist(), valid), key=lambda x: x[0], reverse=True)
        return ranked

    def _vector_search_memories(self, cur, query: str, query_vec: Optional[List[float]], limit: int) -> List[Dict[str, Any]]:
        """Hybrid keyword + semantic search against user_memories."""
        results_by_key: Dict[str, Dict[str, Any]] = {}

        # 1. Semantic vector match
        if query_vec is not None:
            if self.has_pgvector:
                cur.execute(
                    """
                    SELECT category, memory_key, memory_text, 1 - (embedding <=> %s::vector) AS sim
                    FROM user_memories
                    WHERE embedding IS NOT NULL
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s;
                    """,
                    (query_vec, query_vec, limit),
                )
                for cat, key, text, sim in cur.fetchall():
                    if sim is not None and sim >= 0.30:
                        results_by_key[key] = {"category": cat, "key": key, "content": text, "score": float(sim)}
            else:
                cur.execute("SELECT category, memory_key, memory_text, embedding_arr FROM user_memories WHERE embedding_arr IS NOT NULL;")
                q_np = np.asarray(query_vec, dtype=np.float32)
                for sim, row in self._rank_candidates_numpy(q_np, cur.fetchall(), vec_index=3)[:limit]:
                    if sim >= 0.30:
                        results_by_key[row[1]] = {"category": row[0], "key": row[1], "content": row[2], "score": float(sim)}

        # 2. Keyword boost (guarantees exact word matches even if phrasing is short)
        clean_q = f"%{query.lower().strip()}%"
        cur.execute(
            """
            SELECT category, memory_key, memory_text
            FROM user_memories
            WHERE memory_key ILIKE %s OR memory_text ILIKE %s OR category ILIKE %s
            ORDER BY updated_at DESC
            LIMIT %s;
            """,
            (clean_q, clean_q, clean_q, limit),
        )
        for cat, key, text in cur.fetchall():
            if key not in results_by_key:
                results_by_key[key] = {"category": cat, "key": key, "content": text, "score": 0.90}
            else:
                results_by_key[key]["score"] = max(results_by_key[key]["score"], 0.95)

        ranked = sorted(results_by_key.values(), key=lambda x: x["score"], reverse=True)
        return ranked[:limit]

    def _vector_search_interactions(
        self,
        cur,
        query_vec: Optional[List[float]],
        limit: int = 4,
        exclude_recent_n: int = 10,
        min_similarity: float = 0.42,
    ) -> List[Dict[str, Any]]:
        """Finds past meaningful conversations outside the active sliding window."""
        if query_vec is None:
            return []

        cur.execute("SELECT COALESCE(MAX(id), 0) FROM interactions;")
        max_id = cur.fetchone()[0] or 0
        cutoff_id = max(0, max_id - exclude_recent_n)

        hits: List[Dict[str, Any]] = []
        if self.has_pgvector:
            cur.execute(
                """
                SELECT id, user_input, assistant_reply, channel, created_at,
                       1 - (embedding <=> %s::vector) AS sim
                FROM interactions
                WHERE id <= %s AND COALESCE(is_trivial, FALSE) = FALSE AND intent_detected = 'CHAT' AND embedding IS NOT NULL
                ORDER BY embedding <=> %s::vector
                LIMIT %s;
                """,
                (query_vec, cutoff_id, query_vec, limit),
            )
            for row_id, u_in, a_rep, ch, ts, sim in cur.fetchall():
                if sim is not None and sim >= min_similarity:
                    hits.append({
                        "id": row_id,
                        "user_input": u_in,
                        "assistant_reply": a_rep,
                        "channel": ch or "system",
                        "created_at": str(ts),
                        "score": float(sim),
                    })
        else:
            cur.execute(
                """
                SELECT id, user_input, assistant_reply, channel, created_at, embedding_arr
                FROM interactions
                WHERE id <= %s AND COALESCE(is_trivial, FALSE) = FALSE AND intent_detected = 'CHAT' AND embedding_arr IS NOT NULL;
                """,
                (cutoff_id,),
            )
            q_np = np.asarray(query_vec, dtype=np.float32)
            for sim, row in self._rank_candidates_numpy(q_np, cur.fetchall(), vec_index=5)[:limit]:
                if sim >= min_similarity:
                    hits.append({
                        "id": row[0],
                        "user_input": row[1],
                        "assistant_reply": row[2],
                        "channel": row[3] or "system",
                        "created_at": str(row[4]),
                        "score": float(sim),
                    })
        return hits

    # ------------------------------------------------------------------
    # Public Memory API
    # ------------------------------------------------------------------
    def save_memory(self, category: str, key: str, content: str) -> bool:
        """Stores or updates a semantic memory entry with its bge-m3 embedding."""
        clean_key = re.sub(r"[^a-z0-9_]+", "_", key.lower().strip()).strip("_") or "general_fact"
        clean_content = content.strip()
        now = datetime.now().isoformat()

        # Mirror to SQLite first for offline resilience
        try:
            with self._get_sqlite_conn() as conn:
                conn.execute(
                    """
                    INSERT INTO user_memories (category, key, content, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        category=excluded.category,
                        content=excluded.content,
                        updated_at=excluded.updated_at;
                    """,
                    (category, clean_key, clean_content, now),
                )
        except Exception as e:
            logger.debug(f"SQLite mirror note: {e}")

        if not self.use_postgres:
            logger.info(f"💾 Saved memory (SQLite) [{category}] {clean_key}: {clean_content}")
            return True

        vec = self.embed_text(f"{clean_key}: {clean_content}")
        try:
            with self._get_pg_conn() as conn:
                cur = conn.cursor()
                if self.has_pgvector:
                    cur.execute(
                        """
                        INSERT INTO user_memories (category, memory_key, memory_text, frequency, updated_at, embedding, embedding_arr)
                        VALUES (%s, %s, %s, 1, CURRENT_TIMESTAMP, %s, %s)
                        ON CONFLICT (memory_key) DO UPDATE SET
                            category = EXCLUDED.category,
                            memory_text = EXCLUDED.memory_text,
                            frequency = user_memories.frequency + 1,
                            updated_at = CURRENT_TIMESTAMP,
                            embedding = COALESCE(EXCLUDED.embedding, user_memories.embedding),
                            embedding_arr = COALESCE(EXCLUDED.embedding_arr, user_memories.embedding_arr);
                        """,
                        (category, clean_key, clean_content, vec, vec),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO user_memories (category, memory_key, memory_text, frequency, updated_at, embedding_arr)
                        VALUES (%s, %s, %s, 1, CURRENT_TIMESTAMP, %s)
                        ON CONFLICT (memory_key) DO UPDATE SET
                            category = EXCLUDED.category,
                            memory_text = EXCLUDED.memory_text,
                            frequency = user_memories.frequency + 1,
                            updated_at = CURRENT_TIMESTAMP,
                            embedding_arr = COALESCE(EXCLUDED.embedding_arr, user_memories.embedding_arr);
                        """,
                        (category, clean_key, clean_content, vec),
                    )
                conn.commit()
            logger.info(f"💾 Saved vectorized memory [{category}] {clean_key}: {clean_content}")
            return True
        except Exception as e:
            logger.error(f"Failed to save PostgreSQL memory: {e}")
            return False

    def recall_memories(self, query: str, limit: int = 5) -> List[Dict[str, str]]:
        """Searches user_memories using semantic vector similarity + keyword match."""
        if self.use_postgres:
            try:
                q_vec = self.embed_text(query)
                with self._get_pg_conn() as conn:
                    cur = conn.cursor()
                    return self._vector_search_memories(cur, query, q_vec, limit)
            except Exception as e:
                logger.error(f"PostgreSQL recall failed: {e}")

        # SQLite fallback
        clean_q = f"%{query.lower().strip()}%"
        try:
            with self._get_sqlite_conn() as conn:
                rows = conn.execute(
                    """
                    SELECT category, key, content FROM user_memories
                    WHERE key LIKE ? OR content LIKE ? OR category LIKE ?
                    ORDER BY updated_at DESC LIMIT ?;
                    """,
                    (clean_q, clean_q, clean_q, limit),
                ).fetchall()
                return [{"category": r["category"], "key": r["key"], "content": r["content"]} for r in rows]
        except Exception as e:
            logger.error(f"Failed to recall memories: {e}")
            return []

    def get_top_memories(self, limit: int = 8) -> List[Dict[str, str]]:
        """Returns the highest-priority/most recent memories for baseline system context."""
        if self.use_postgres:
            try:
                with self._get_pg_conn() as conn:
                    cur = conn.cursor()
                    cur.execute(
                        """
                        SELECT category, memory_key, memory_text
                        FROM user_memories
                        ORDER BY updated_at DESC, frequency DESC
                        LIMIT %s;
                        """,
                        (limit,),
                    )
                    return [{"category": r[0], "key": r[1], "content": r[2]} for r in cur.fetchall()]
            except Exception as e:
                logger.debug(f"Could not load PG top memories: {e}")

        try:
            with self._get_sqlite_conn() as conn:
                rows = conn.execute(
                    "SELECT category, key, content FROM user_memories ORDER BY updated_at DESC LIMIT ?;",
                    (limit,),
                ).fetchall()
                return [{"category": r["category"], "key": r["key"], "content": r["content"]} for r in rows]
        except Exception as e:
            logger.debug(f"Could not load SQLite top memories: {e}")
            return []

    def log_interaction(
        self,
        user_input: str,
        assistant_reply: str,
        intent_detected: str = "CHAT",
        latency_ms: float = 0.0,
        channel: str = "system",
        is_trivial: bool = False,
    ) -> Optional[int]:
        """Persists a conversation turn across all gateways and embeds non-trivial episodes."""
        # Always mirror to SQLite
        try:
            with self._get_sqlite_conn() as sconn:
                sconn.execute(
                    """
                    INSERT INTO interactions (user_input, assistant_reply, intent_detected, channel, is_trivial, latency_ms)
                    VALUES (?, ?, ?, ?, ?, ?);
                    """,
                    (user_input, assistant_reply, intent_detected, channel, 1 if is_trivial else 0, latency_ms),
                )
        except Exception:
            pass

        if not self.use_postgres:
            return None

        vec = None if is_trivial else self.embed_text(f"User: {user_input}\nJ.A.R.V.I.S.: {assistant_reply}")
        try:
            with self._get_pg_conn() as conn:
                cur = conn.cursor()
                if self.has_pgvector:
                    cur.execute(
                        """
                        INSERT INTO interactions
                            (user_input, assistant_reply, intent_detected, latency_ms, channel, is_trivial, embedding, embedding_arr)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING id;
                        """,
                        (user_input, assistant_reply, intent_detected, latency_ms, channel, is_trivial, vec, vec),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO interactions
                            (user_input, assistant_reply, intent_detected, latency_ms, channel, is_trivial, embedding_arr)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        RETURNING id;
                        """,
                        (user_input, assistant_reply, intent_detected, latency_ms, channel, is_trivial, vec),
                    )
                row_id = cur.fetchone()[0]
                conn.commit()
                return row_id
        except Exception as e:
            logger.debug(f"Failed to log PG interaction: {e}")
            return None

    def get_recent_interactions(
        self,
        limit: int = 10,
        include_trivial: bool = False,
        chat_only: bool = False,
        max_age_hours: Optional[int] = 24,
    ) -> List[Dict[str, str]]:
        """Loads recent shared interactions chronologically across Voice, Telegram, and CLI."""
        if self.use_postgres:
            try:
                with self._get_pg_conn() as conn:
                    cur = conn.cursor()
                    conditions = []
                    if not include_trivial:
                        conditions.append("COALESCE(is_trivial, FALSE) = FALSE")
                    if chat_only:
                        conditions.append("intent_detected = 'CHAT'")
                    if max_age_hours:
                        conditions.append(f"created_at >= NOW() - INTERVAL '{int(max_age_hours)} hours'")
                    where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
                    cur.execute(
                        f"""
                        SELECT user_input, assistant_reply, channel, created_at
                        FROM interactions
                        {where_clause}
                        ORDER BY id DESC
                        LIMIT %s;
                        """,
                        (limit,),
                    )
                    rows = cur.fetchall()
                    rows.reverse()
                    return [
                        {"user_input": r[0], "assistant_reply": r[1], "channel": r[2] or "system", "created_at": str(r[3])}
                        for r in rows
                    ]
            except Exception as e:
                logger.debug(f"Could not fetch PG recent interactions: {e}")

        try:
            with self._get_sqlite_conn() as sconn:
                conditions = []
                if not include_trivial:
                    conditions.append("is_trivial = 0")
                if chat_only:
                    conditions.append("intent_detected = 'CHAT'")
                where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
                rows = sconn.execute(
                    f"SELECT user_input, assistant_reply, channel, created_at FROM interactions {where_clause} ORDER BY id DESC LIMIT ?;",
                    (limit,),
                ).fetchall()
                rows = list(reversed(rows))
                return [
                    {"user_input": r["user_input"], "assistant_reply": r["assistant_reply"], "channel": r["channel"], "created_at": str(r["created_at"])}
                    for r in rows
                ]
        except Exception:
            return []

    def build_semantic_context(self, query: str, mem_limit: int = 5, chat_limit: int = 4, exclude_recent_n: int = 10) -> str:
        """Constructs grounded semantic context from both durable facts and relevant past episodes."""
        memories: List[Dict[str, Any]] = []
        episodes: List[Dict[str, Any]] = []

        if self.use_postgres:
            try:
                q_vec = self.embed_text(query)
                with self._get_pg_conn() as conn:
                    cur = conn.cursor()
                    memories = self._vector_search_memories(cur, query, q_vec, limit=mem_limit)
                    episodes = self._vector_search_interactions(
                        cur, q_vec, limit=chat_limit, exclude_recent_n=exclude_recent_n
                    )
            except Exception as e:
                logger.debug(f"Semantic context retrieval note: {e}")

        # Ensure baseline profile facts are still included if semantic query matched few facts
        if len(memories) < 3:
            existing_keys = {m["key"] for m in memories}
            for fallback_mem in self.get_top_memories(limit=4):
                if fallback_mem["key"] not in existing_keys:
                    memories.append(fallback_mem)
                    existing_keys.add(fallback_mem["key"])
                if len(memories) >= mem_limit:
                    break

        sections: List[str] = []
        if memories:
            lines = ["RELEVANT FACTS & PREFERENCES REGARDING SIR (LÊ ĐỨC ANH):"]
            for m in memories:
                lines.append(f"• [{m['category']}] {m['key']}: {m['content']}")
            sections.append("\n".join(lines))

        if episodes:
            lines = ["RELEVANT PAST CONVERSATIONS FROM LONG-TERM MEMORY:"]
            for ep in episodes:
                lines.append(f"• ({ep['channel']}, {ep['created_at'][:16]}) Sir: \"{ep['user_input'][:160]}\" -> J.A.R.V.I.S.: \"{ep['assistant_reply'][:180]}\"")
            sections.append("\n".join(lines))

        return "\n\n".join(sections)

    def extract_and_store_facts_sync(self, user_input: str, assistant_reply: str, model_name: str = "qwen2.5:7b") -> int:
        """
        Extracts durable personal facts, preferences, projects, or corrections from a dialogue turn.
        Deduplicates against existing semantic memories to avoid near-duplicate keys.
        Intended to run in a background thread/executor so user response latency is unaffected.
        """
        if len(user_input.strip().split()) < 4:
            return 0
        # Skip fact extraction on pure recall/question turns about already-stored info
        low_in = user_input.lower().strip()
        if any(q in low_in for q in ["bạn nhớ gì", "cho tôi biết lại", "nhắc lại", "what do you remember", "do you remember"]):
            return 0

        existing_memories = self.recall_memories(user_input, limit=5)
        existing_block = "\n".join(f"- {m['key']}: {m['content']}" for m in existing_memories) if existing_memories else "(none)"

        prompt = (
            "Extract ONLY genuinely NEW or UPDATED personal facts, preferences, habits, projects, or explicit corrections about Sir from this exchange.\n"
            "Do NOT duplicate facts already listed under EXISTING MEMORIES below. Do NOT extract questions, greetings, or commands.\n"
            'Return JSON ONLY: {"facts": [{"category": "preference|lifestyle|coding|academic|schedule|general", "key": "short_snake_case", "content": "Concise English sentence starting with Sir...", "confidence": 0.0, "evidence_quote": "Exact quote"}]}\n'
            'If nothing genuinely new was stated, return {"facts": []}.\n\n'
            f"EXISTING MEMORIES:\n{existing_block}\n\n"
            f"Sir said: {user_input}\n"
            f"J.A.R.V.I.S. replied: {assistant_reply}"
        )
        try:
            from jarvis.core.compute_scheduler import PRIORITY_BACKGROUND, llm_arbiter
            resp = llm_arbiter.run_sync(
                lambda: ollama.chat(
                    model=model_name,
                    messages=[{"role": "user", "content": prompt}],
                    format="json",
                    options={"temperature": 0.1},
                ),
                priority=PRIORITY_BACKGROUND,
                timeout=25.0,
            )
            raw = (resp.message.content or "").strip()
            data = json.loads(raw)
            facts = data.get("facts", [])
            saved = 0
            for item in facts[:3]:
                cat = item.get("category", "general")
                if cat not in {"preference", "lifestyle", "coding", "academic", "schedule", "general"}:
                    cat = "general"
                key = (item.get("key") or "").strip()
                content = (item.get("content") or "").strip()
                quote = (item.get("evidence_quote") or "").strip()`r`n                confidence = item.get("confidence", 0)`r`n                if key and content and len(content) >= 8 and confidence >= 0.85 and quote and quote.casefold() in utterance.casefold():
                    if self.save_memory(cat, key, content):
                        saved += 1
            return saved
        except Exception as e:
            logger.debug(f"Background fact extraction skipped: {e}")
            return 0


# Global singleton instance
memory_manager = MemoryManager()


@registry.register(name="store_memory", schema_cls=MemoryStoreSchema)
async def handle_store_memory(params: MemoryStoreSchema) -> str:
    """Stores a fact, preference, or habit about Sir into persistent vector memory."""
    success = memory_manager.save_memory(
        category=params.category,
        key=params.key,
        content=params.content,
    )
    if success:
        return f"I have committed that to long-term memory: '{params.content}', sir."
    return "I encountered an error persisting that information to memory, sir."


@registry.register(name="recall_memory", schema_cls=MemoryRecallSchema)
async def handle_recall_memory(params: MemoryRecallSchema) -> str:
    """Recalls stored facts or preferences about Sir using semantic vector search."""
    query = params.query.strip()
    memories = memory_manager.recall_memories(query, limit=5)
    if not memories:
        return f"I found no stored memories matching '{query}', sir."

    lines = [f"Recalled memories regarding '{query}', sir:"]
    for m in memories:
        lines.append(f"• [{m['category'].upper()}] {m['content']}")
    return "\n".join(lines)
