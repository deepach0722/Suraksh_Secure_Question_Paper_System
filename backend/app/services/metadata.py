import json
from pathlib import Path

from ..config import settings
from .database import connect_database

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None


class MetadataStore:
    """PostgreSQL metadata store with JSON fallback for local development."""

    def __init__(self):
        self.fallback_path = Path(settings.storage_dir) / "metadata.json"
        self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
        self.use_postgres = False

        if psycopg is not None:
            try:
                with connect_database(connect_timeout=5) as conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS secure_papers (
                            paper_id TEXT PRIMARY KEY,
                            exam_name TEXT NOT NULL,
                            question_count INTEGER NOT NULL,
                            source_numbers JSONB NOT NULL,
                            storage_path TEXT NOT NULL,
                            metadata JSONB NOT NULL,
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        )
                        """
                    )
                    conn.commit()

                self.use_postgres = True

            except Exception as exc:
                if settings.app_env == "development":
                    raise RuntimeError(
                        "Could not connect to the configured local development PostgreSQL database."
                    ) from exc
                self.use_postgres = False

    @property
    def mode(self):
        return "postgresql" if self.use_postgres else "json-fallback"

    def _read_fallback(self):
        if not self.fallback_path.exists():
            return {}

        return json.loads(
            self.fallback_path.read_text(encoding="utf-8")
        )

    def _write_fallback(self, data):
        self.fallback_path.write_text(
            json.dumps(data, indent=2),
            encoding="utf-8"
        )

    def save(
        self,
        paper_id,
        exam_name,
        question_count,
        source_numbers,
        object_name,
        metadata
    ):
        if self.use_postgres:
            with connect_database() as conn:
                conn.execute(
                    """
                    INSERT INTO secure_papers
                    (
                        paper_id,
                        exam_name,
                        question_count,
                        source_numbers,
                        storage_path,
                        metadata
                    )
                    VALUES (%s, %s, %s, %s::jsonb, %s, %s::jsonb)

                    ON CONFLICT (paper_id) DO UPDATE SET
                        metadata = EXCLUDED.metadata,
                        storage_path = EXCLUDED.storage_path
                    """,
                    (
                        paper_id,
                        exam_name,
                        question_count,
                        json.dumps(source_numbers),
                        object_name,
                        json.dumps(metadata),
                    ),
                )
                conn.commit()

            return

        data = self._read_fallback()

        data[paper_id] = {
            "paper_id": paper_id,
            "exam_name": exam_name,
            "question_count": question_count,
            "source_numbers": source_numbers,
            "storage_path": object_name,
            "metadata": metadata,
        }

        self._write_fallback(data)

    def get(self, paper_id):
        if self.use_postgres:
            with connect_database() as conn:
                row = conn.execute(
                    """
                    SELECT
                        paper_id,
                        exam_name,
                        question_count,
                        source_numbers,
                        storage_path,
                        metadata
                    FROM secure_papers
                    WHERE paper_id = %s
                    """,
                    (paper_id,),
                ).fetchone()

            if not row:
                return None

            return {
                "paper_id": row[0],
                "exam_name": row[1],
                "question_count": row[2],
                "source_numbers": row[3],
                "storage_path": row[4],
                "metadata": row[5],
            }

        return self._read_fallback().get(paper_id)

    def rewrap_all_data_keys(self, security_manager, new_key_version):
        """Atomically update stored envelopes while leaving PDF objects untouched."""
        if not self.use_postgres:
            raise RuntimeError("Key rotation requires the transactional PostgreSQL metadata store.")
        with connect_database() as conn:
            rows = conn.execute(
                "SELECT paper_id, metadata FROM secure_papers ORDER BY paper_id FOR UPDATE"
            ).fetchall()
            updates = []
            for paper_id, stored_metadata in rows:
                metadata = dict(stored_metadata or {})
                if not metadata.get("encrypted_aes_key"):
                    continue
                old_version = int(metadata.get("key_version", 1))
                if old_version == int(new_key_version):
                    continue
                updates.append((paper_id, security_manager.rewrap_metadata(metadata, new_key_version)))
            for paper_id, metadata in updates:
                serialized = json.dumps(metadata)
                conn.execute("UPDATE secure_papers SET metadata=%s::jsonb WHERE paper_id=%s", (serialized, paper_id))
                conn.execute("UPDATE generated_papers SET security_metadata=%s::jsonb WHERE paper_id=%s", (serialized, paper_id))
        return len(updates)

    def rotate_all_envelopes(self, security_manager, *, dry_run=False, batch_size=100, progress=None,
                             scope_bank_ids=None, scope_paper_ids=None):
        """Rewrap every persisted envelope in restart-safe, committed batches.

        Ciphertext and nonces are never rewritten. A session advisory lock
        serializes rotation workers; row locks protect each batch from normal
        writers. If interrupted, the active key version and already committed
        rows remain valid, and a later invocation resumes that active version.
        """
        if not self.use_postgres:
            raise RuntimeError("Key rotation requires the transactional PostgreSQL metadata store.")
        if not 1 <= int(batch_size) <= 1000:
            raise ValueError("Rotation batch size must be between 1 and 1000.")

        # All identifiers are fixed application constants, never caller input.
        specs = (
            ("secure_papers", "paper_id", "metadata", "paper"),
            ("question_banks", "bank_id", "source_security_metadata", "source"),
            ("question_bank_questions", "question_id, bank_id", "content_security_metadata", "question"),
            ("question_classification_attempts", "attempt_id", "result_security_metadata", "attempt"),
        )
        totals = {name: 0 for name in ("paper", "source", "question", "attempt")}
        lock_id = 0x535552414B53484B  # stable identifier unique to Suraksh key rotation

        def scope_clause(table, alias=None):
            if table in {"secure_papers", "generated_papers"} and scope_paper_ids is not None:
                column = f"{alias or table}.paper_id"
                return f" AND {column}=ANY(%s)", [list(scope_paper_ids)]
            if table in {"question_banks", "question_bank_questions", "question_classification_attempts"} and scope_bank_ids is not None:
                column = f"{alias or table}.bank_id"
                return f" AND {column}=ANY(%s)", [list(scope_bank_ids)]
            return "", []

        with connect_database() as conn:
            conn.execute("SELECT pg_advisory_lock(%s)", (lock_id,))
            try:
                active_version = int(security_manager.provider.active_wrapping_key_version)
                inventory = {}
                eligible = {}
                pending = 0
                for table, _id, metadata_col, family in specs:
                    scope_sql, scope_params = scope_clause(table)
                    query = f"""SELECT COUNT(*) FROM {table}
                                WHERE {metadata_col}->>'encrypted_aes_key' IS NOT NULL
                                  AND COALESCE({metadata_col}->>'key_version', '1') <> %s{scope_sql}"""
                    count = int(conn.execute(query, (str(active_version), *scope_params)).fetchone()[0])
                    inventory[family] = count
                    pending += count
                    all_scope_sql, all_scope_params = scope_clause(table)
                    eligible[family] = int(conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {metadata_col}->>'encrypted_aes_key' IS NOT NULL{all_scope_sql}",
                        tuple(all_scope_params),
                    ).fetchone()[0])
                # generated_papers duplicates the secure_papers envelope for
                # viewing. It is updated atomically with its canonical paper row.
                orphan_scope_sql, orphan_scope_params = scope_clause("generated_papers", "gp")
                orphan_count = int(conn.execute(
                    f"""SELECT COUNT(*) FROM generated_papers gp
                       WHERE gp.security_metadata->>'encrypted_aes_key' IS NOT NULL
                         AND COALESCE(gp.security_metadata->>'key_version', '1') <> %s
                         AND NOT EXISTS (SELECT 1 FROM secure_papers sp WHERE sp.paper_id=gp.paper_id){orphan_scope_sql}""",
                    (str(active_version), *orphan_scope_params),
                ).fetchone()[0])
                inventory["paper"] += orphan_count
                eligible_orphan_scope_sql, eligible_orphan_scope_params = scope_clause("generated_papers", "gp")
                eligible["paper"] += int(conn.execute(
                    "SELECT COUNT(*) FROM generated_papers gp WHERE gp.security_metadata->>'encrypted_aes_key' IS NOT NULL "
                    "AND NOT EXISTS (SELECT 1 FROM secure_papers sp WHERE sp.paper_id=gp.paper_id)" + eligible_orphan_scope_sql,
                    tuple(eligible_orphan_scope_params),
                ).fetchone()[0])
                pending += orphan_count
                if dry_run:
                    planned = inventory if pending else eligible
                    return {"status": "dry_run", "active_key_version": active_version,
                            "resumable_envelopes": inventory, "envelopes_to_rewrap": planned,
                            "pending_total": sum(planned.values()),
                            "action": "resume_active_rotation" if pending else "start_new_rotation"}

                # If a prior request committed only some batches, continue its
                # already-active version. Otherwise create a new key version.
                target_version = active_version if pending else int(security_manager.provider.rotate_wrapping_key())
                families = (
                    ("secure_papers", "paper_id", "metadata", False),
                    ("question_banks", "bank_id", "source_security_metadata", False),
                    ("question_bank_questions", "question_id, bank_id", "content_security_metadata", False),
                    ("question_classification_attempts", "attempt_id", "result_security_metadata", False),
                    ("generated_papers", "paper_id", "security_metadata", True),
                )
                for table, id_columns, metadata_col, orphan_papers in families:
                    id_select = id_columns
                    where = f"{metadata_col}->>'encrypted_aes_key' IS NOT NULL AND COALESCE({metadata_col}->>'key_version', '1') <> %s"
                    if orphan_papers:
                        where += " AND NOT EXISTS (SELECT 1 FROM secure_papers sp WHERE sp.paper_id=generated_papers.paper_id)"
                    family_scope_sql, family_scope_params = scope_clause(
                        table, "generated_papers" if table == "generated_papers" else None
                    )
                    where += family_scope_sql
                    while True:
                        rows = conn.execute(
                            f"SELECT {id_select}, {metadata_col} FROM {table} WHERE {where} "
                            f"ORDER BY {id_select.replace(', ', ', ')} LIMIT %s FOR UPDATE SKIP LOCKED",
                            (str(target_version), *family_scope_params, int(batch_size)),
                        ).fetchall()
                        if not rows:
                            conn.commit()
                            break
                        for row in rows:
                            if table == "question_bank_questions":
                                record_key = (row[0], row[1])
                                metadata = row[2]
                            else:
                                record_key = row[0]
                                metadata = row[1]
                            paper_signature = table == "secure_papers" or (
                                table == "generated_papers" and isinstance(metadata, dict)
                                and metadata.get("paper_id") and metadata.get("sha256_hash")
                            )
                            updated = (
                                security_manager.rewrap_metadata(metadata, target_version)
                                if paper_signature
                                else security_manager.rewrap_envelope_metadata(metadata, target_version)
                            )
                            conn.execute(
                                f"UPDATE {table} SET {metadata_col}=%s::jsonb WHERE " +
                                ("question_id=%s AND bank_id=%s" if table == "question_bank_questions" else f"{id_columns}=%s"),
                                (json.dumps(updated), *record_key) if isinstance(record_key, tuple)
                                else (json.dumps(updated), record_key),
                            )
                            if table == "secure_papers":
                                # Keep the generated-paper duplicate in sync with
                                # the canonical signed secure-paper metadata.
                                conn.execute("UPDATE generated_papers SET security_metadata=%s::jsonb WHERE paper_id=%s",
                                             (json.dumps(updated), record_key))
                            family = ("paper" if table in {"secure_papers", "generated_papers"} else
                                      "source" if table == "question_banks" else
                                      "question" if table == "question_bank_questions" else "attempt")
                            totals[family] += 1
                        conn.commit()
                        if progress:
                            progress({"event": "KEY_ROTATION_BATCH_COMPLETED", "table": table,
                                      "batch_count": len(rows), "completed": dict(totals),
                                      "key_version": target_version})
                # Detect concurrent inserts or malformed/unprocessed metadata
                # rather than reporting a successful partial rotation.
                remaining = {}
                for table, _id, metadata_col, family in specs:
                    remain_scope_sql, remain_scope_params = scope_clause(table)
                    remaining[family] = int(conn.execute(
                        f"SELECT COUNT(*) FROM {table} WHERE {metadata_col}->>'encrypted_aes_key' IS NOT NULL "
                        f"AND COALESCE({metadata_col}->>'key_version', '1') <> %s{remain_scope_sql}",
                        (str(target_version), *remain_scope_params)
                    ).fetchone()[0])
                remaining_orphan_scope_sql, remaining_orphan_scope_params = scope_clause("generated_papers", "gp")
                remaining_orphans = int(conn.execute(
                    """SELECT COUNT(*) FROM generated_papers gp WHERE gp.security_metadata->>'encrypted_aes_key' IS NOT NULL
                       AND COALESCE(gp.security_metadata->>'key_version', '1') <> %s
                       AND NOT EXISTS (SELECT 1 FROM secure_papers sp WHERE sp.paper_id=gp.paper_id)""" +
                    remaining_orphan_scope_sql,
                    (str(target_version), *remaining_orphan_scope_params),
                ).fetchone()[0])
                remaining["paper"] += remaining_orphans
                if any(remaining.values()):
                    raise RuntimeError("Key rotation is incomplete; remaining envelopes were retained for retry.")
                return {"status": "rotated", "key_version": target_version,
                        "rewrapped": totals, "rewrapped_total": sum(totals.values()),
                        "remaining": remaining}
            finally:
                # Release a session lock even after a SQL or unwrap error.
                # Committed batches remain durable; any open batch is rolled back.
                conn.rollback()
                conn.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))
                conn.commit()
