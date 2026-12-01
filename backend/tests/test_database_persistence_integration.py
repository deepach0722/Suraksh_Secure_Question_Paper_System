"""Opt-in local PostgreSQL end-to-end persistence test.

Run only against the verified development database with
SURAKSH_RUN_DB_INTEGRATION=1 and APP_ENV=development. The test inserts unique
fixture rows and removes only those rows and its uploaded temporary source file.
"""
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import hashlib
import json
import secrets
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
from unittest.mock import patch

from app.config import settings


class ExplicitIntegrationTestKeyProvider:
    """Explicit test-only envelope provider using a fixed non-production key."""
    test_only = True
    key_wrap_algorithm = "AES-256-GCM-TEST-WRAP"
    signature_algorithm = "TEST-ONLY"
    def __init__(self):
        self._active_version = 1

    @property
    def active_wrapping_key_version(self):
        return self._active_version

    @staticmethod
    def _test_wrap_key(version):
        return hashlib.sha256(f"Suraksh local integration only wrapping key v{version}".encode()).digest()

    def ensure_keys(self):
        pass

    def wrap_data_key(self, key, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = secrets.token_bytes(12)
        version = int(key_version or self._active_version)
        return nonce + AESGCM(self._test_wrap_key(version)).encrypt(nonce, key, f"integration-test-wrap:{version}".encode())

    def unwrap_data_key(self, wrapped, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        version = int(key_version or self._active_version)
        return AESGCM(self._test_wrap_key(version)).decrypt(wrapped[:12], wrapped[12:], f"integration-test-wrap:{version}".encode())

    def rewrap_data_key(self, wrapped, old_version, new_version):
        return self.wrap_data_key(self.unwrap_data_key(wrapped, old_version), new_version)

    def rotate_wrapping_key(self):
        self._active_version += 1
        return self._active_version

    @staticmethod
    def sign_digest(digest):
        return __import__("hmac").new(b"integration-only-signing-key", digest, hashlib.sha256).digest()

    @staticmethod
    def verify_digest(signature, digest):
        expected = ExplicitIntegrationTestKeyProvider.sign_digest(digest)
        if not __import__("hmac").compare_digest(signature, expected):
            raise ValueError("Test signature mismatch")


class DatabasePaperPersistenceIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get("SURAKSH_RUN_DB_INTEGRATION") != "1":
            raise unittest.SkipTest("Set SURAKSH_RUN_DB_INTEGRATION=1 to run local PostgreSQL integration tests.")
        target = urlsplit(settings.database_dsn)
        if settings.app_env != "development" or (target.hostname, target.port, target.path) != ("127.0.0.1", 54329, "/suraksh_dev"):
            raise RuntimeError("Integration test refuses any database except 127.0.0.1:54329/suraksh_dev.")

        # This explicitly scoped test provider permits DB-only generation and
        # retrieval tests. It cannot encrypt, decrypt, or sign anything and is
        # never available to production application configuration.
        settings.security_key_provider = "kms"

        from fastapi.testclient import TestClient
        from pptx import Presentation
        with patch("app.services.security.create_key_provider", return_value=ExplicitIntegrationTestKeyProvider()):
            from app import main

        cls.TestClient = TestClient
        cls.Presentation = Presentation
        cls.main = main

    def test_upload_generate_retrieve_after_backend_restart(self):
        from app.services.database import connect_database
        from app.services.auth import create_access_token
        import pymupdf as fitz

        fixture_user = {"sub": "0", "username": "local-db-integration", "role": "CONTROLLER", "center_id": None}
        self.main.app.dependency_overrides[self.main.require_master_admin] = lambda: fixture_user
        self.main.app.dependency_overrides[self.main.get_current_user] = lambda: fixture_user
        original_classifier = self.main.bloom_classifier
        original_audit = self.main.audit.record
        self.main.audit.record = lambda _event: {"recorded": False, "mode": "integration-test"}

        class DeterministicClassifier:
            async def classify_question(self, question):
                level = "Apply" if "Calculate" in question["text"] else "Understand"
                scores = {item: (0.97 if item == level else 0.006) for item in
                          ("Remember", "Understand", "Apply", "Analyze", "Evaluate", "Create")}
                return {
                    "status": "HELD",
                    "classification": {"bloom_level": level, "confidence": 0.97, "scores": scores,
                                        "explanation": "Deterministic local integration fixture classification.", "evidence": []},
                    "verification": {}, "validation": {"decision": "INTEGRATION_FIXTURE"},
                    "hold_reason": "Explicit faculty review is required before approval.",
                    "attempts": [{"type": "CLASSIFIER", "number": 1,
                                  "model": "local-integration-fixture",
                                  "result": {"evidence": question["text"]},
                                  "validation_errors": []}], "events": [],
                    "classifier_model": "local-integration-fixture", "verifier_model": None,
                }

        self.main.bloom_classifier = DeterministicClassifier()

        bank_id = paper_id = None
        bank_ids = []
        source_paths = []
        fixture_filename = f"suraksh-integration-{uuid4().hex}.pptx"
        fixture_pdf_filename = f"suraksh-integration-{uuid4().hex}.pdf"
        server_processes = []
        try:
            presentation = self.__class__.Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[6])
            box = slide.shapes.add_textbox(100, 100, 8000000, 6000000)
            box.text = (
                "Unit 1: Algebra\n"
                "1. Explain how a linear equation is solved.\n"
                "2. Calculate x when 2x + 4 = 10.\n"
                "Unit 2: Geometry\n"
                "3. Explain why the angles of a triangle sum to 180 degrees.\n"
                "4. Calculate the area of a triangle with base 8 and height 5."
            )
            with tempfile.NamedTemporaryFile(suffix=".pptx") as input_file:
                presentation.save(input_file.name)
                input_file.seek(0)
                pptx_bytes = input_file.read()
                with self.TestClient(self.main.app, client=("127.0.0.1", 54322)) as client:
                    upload = client.post(
                        "/api/question-bank/upload",
                        files={"file": (fixture_filename, pptx_bytes, "application/vnd.openxmlformats-officedocument.presentationml.presentation")},
                    )
            self.assertEqual(upload.status_code, 200, upload.text)
            bank = upload.json()
            bank_id = bank["bank_id"]
            self.assertEqual(bank["question_count"], 4)
            self.assertEqual(bank["status"], "COMPLETE")
            self.assertEqual({q["topic"] for q in bank["questions"]}, {"Algebra", "Geometry"})
            self.assertEqual(bank["approved_count"], 0)
            self.assertEqual(bank["held_count"], 4)
            self.assertTrue(all(q["classification_status"] == "HELD" for q in bank["questions"]))
            # Generation gets approved questions only after explicit faculty
            # review, even when the deterministic classifier fixture is confident.
            with self.TestClient(self.main.app) as client:
                for question in bank["questions"]:
                    evidence = " ".join(question["text"].split()[:6])
                    reviewed = client.post(
                        f"/api/question-bank/{bank_id}/questions/{question['question_id']}/review-approve",
                        json={"bloom_level": question["bloom_level"],
                              "evidence": [evidence],
                              "note": "Faculty verified this classification against the question wording."},
                    )
                    self.assertEqual(reviewed.status_code, 200, reviewed.text)
            bank_ids.append(bank["bank_id"])

            pdf_document = fitz.open()
            pdf_page = pdf_document.new_page()
            pdf_page.insert_text((72, 72),
                "Chapter 1: Chemistry\n"
                "1. Explain how matter changes state.\n"
                "2. Calculate the mass from the given measurements.")
            pdf_bytes = pdf_document.tobytes()
            pdf_document.close()
            with self.TestClient(self.main.app, client=("127.0.0.1", 54325)) as client:
                pdf_upload = client.post(
                    "/api/question-bank/upload",
                    files={"file": (fixture_pdf_filename, pdf_bytes, "application/pdf")},
                )
            self.assertEqual(pdf_upload.status_code, 200, pdf_upload.text)
            pdf_bank = pdf_upload.json()
            self.assertEqual(pdf_bank["question_count"], 2)
            self.assertEqual(pdf_bank["status"], "COMPLETE")
            self.assertEqual({q["topic"] for q in pdf_bank["questions"]}, {"Chemistry"})
            self.assertTrue(all(q["classification_status"] == "HELD" for q in pdf_bank["questions"]))
            bank_ids.append(pdf_bank["bank_id"])

            with self.TestClient(self.main.app) as client:
                questions_response = client.get(f"/api/question-bank/{bank_id}/questions")
            self.assertEqual(questions_response.status_code, 200, questions_response.text)
            self.assertTrue(any("linear equation" in q["text"] for q in questions_response.json()["questions"]))

            with self.TestClient(self.main.app) as client:
                pptx_source = client.get(f"/api/question-bank/{bank_id}/source")
                pdf_source = client.get(f"/api/question-bank/{pdf_bank['bank_id']}/source")
            self.assertEqual(pptx_source.status_code, 200, pptx_source.text)
            self.assertEqual(pdf_source.status_code, 200, pdf_source.text)
            self.assertEqual(hashlib.sha256(pptx_source.content).hexdigest(), hashlib.sha256(pptx_bytes).hexdigest())
            self.assertEqual(hashlib.sha256(pdf_source.content).hexdigest(), hashlib.sha256(pdf_bytes).hexdigest())
            self.assertIn("no-store", pptx_source.headers["cache-control"])

            request_payload = {
                "bank_id": bank_id,
                "number_of_questions": 2,
                "exam_name": "Local Persistence Integration",
                "topics": ["Algebra", "Geometry"],
                "bloom_distribution": {"Understand": 1, "Apply": 1},
            }
            with self.TestClient(self.main.app) as client:
                generated = client.post("/api/exam/generate", json=request_payload)
            self.assertEqual(generated.status_code, 200, generated.text)
            result = generated.json()
            paper_id = result["paper_id"]
            self.assertEqual(result["question_count"], 2)
            self.assertEqual({q["bloom_level"] for q in result["questions"]}, {"Understand", "Apply"})
            selected_ids = {q["question_id"] for q in result["questions"]}
            self.assertEqual(len(selected_ids), 2)

            # Exercise secure-paper signatures and envelope rotation through
            # the real local PostgreSQL metadata tables using test-only keys.
            secure_pdf_plaintext = b"%PDF-1.7\nlocal encrypted-paper rotation fixture"
            secure_package, secure_metadata = self.main.security.secure_pdf(
                secure_pdf_plaintext, paper_id, {"exam_name": "rotation-fixture", "question_count": 1,
                                                  "source_numbers": [1]}
            )
            secure_metadata.update({"storage_reference": "local://integration/rotation-fixture",
                                    "object_name": "integration/rotation-fixture.bin"})
            self.main.metadata_store.save(paper_id, "rotation-fixture", 1, [1],
                                          "integration/rotation-fixture.bin", secure_metadata)
            with connect_database() as conn:
                conn.execute("UPDATE generated_papers SET security_metadata=%s::jsonb WHERE paper_id=%s",
                             (json.dumps(secure_metadata), paper_id))
                conn.commit()

            with self.TestClient(self.main.app) as client:
                retrieved = client.get(f"/api/exam/generated-papers/{paper_id}")
            self.assertEqual(retrieved.status_code, 200, retrieved.text)
            record = retrieved.json()
            expected_blueprint = {
                "number_of_questions": 2,
                "topics": ["Algebra", "Geometry"],
                "bloom_distribution": {"Understand": 1, "Apply": 1},
                "total_marks": None,
            }
            self.assertEqual(record["blueprint"], expected_blueprint)
            self.assertEqual(set(record["selected_question_ids"]), selected_ids)

            with connect_database() as conn:
                source_rows = conn.execute(
                    "SELECT source_path, source_security_metadata FROM question_banks WHERE bank_id = ANY(%s)", (bank_ids,)
                ).fetchall()
                source_paths = [row[0] for row in source_rows]
                self.assertTrue(all(str(row[0]).startswith("local://encrypted-papers/question-banks/") for row in source_rows))
                self.assertTrue(all(isinstance(row[1], dict) and "encrypted_aes_key" in row[1] for row in source_rows))
                self.assertTrue(all("data_key" not in json.dumps(row[1]).lower() for row in source_rows))
                for bank_source_path, _metadata in source_rows:
                    encrypted_source = self.main.object_storage.get_reference(bank_source_path)
                    self.assertNotIn(b"Unit 1: Algebra", encrypted_source)
                question_rows = conn.execute(
                    """SELECT question_text, formatted, confidence_scores, explanation, evidence,
                              validation_result, content_ciphertext, content_security_metadata
                       FROM question_bank_questions WHERE bank_id = ANY(%s)""", (bank_ids,)
                ).fetchall()
                self.assertTrue(question_rows)
                self.assertTrue(all(row[0] == "" and row[1] == {} and row[2] == {} and row[3] is None
                                    and row[4] == [] and row[5] == {} for row in question_rows))
                self.assertTrue(all(row[6] is not None and isinstance(row[7], dict)
                                    and "encrypted_aes_key" in row[7] for row in question_rows))
                attempt_rows = conn.execute(
                    """SELECT result, validation_errors, error, result_ciphertext,
                              result_record_id, result_security_metadata
                       FROM question_classification_attempts WHERE bank_id = ANY(%s)""", (bank_ids,)
                ).fetchall()
                self.assertTrue(attempt_rows)
                self.assertTrue(all(row[0] is None and row[1] == [] and row[2] is None
                                    and row[3] is not None and row[4] and isinstance(row[5], dict)
                                    for row in attempt_rows))

            rotation_scope = {"scope_bank_ids": bank_ids, "scope_paper_ids": [paper_id]}
            dry_run = self.main.metadata_store.rotate_all_envelopes(
                self.main.security, dry_run=True, batch_size=2, **rotation_scope
            )
            self.assertEqual(dry_run["status"], "dry_run")
            self.assertGreater(dry_run["pending_total"], 0)

            with self.assertRaisesRegex(RuntimeError, "simulated rotation interruption"):
                self.main.metadata_store.rotate_all_envelopes(
                    self.main.security, batch_size=2,
                    **rotation_scope,
                    progress=lambda _event: (_ for _ in ()).throw(RuntimeError("simulated rotation interruption")),
                )
            # A committed first batch stays valid; the next invocation resumes
            # version 2 instead of creating another wrapping-key version.
            resumed_inventory = self.main.metadata_store.rotate_all_envelopes(
                self.main.security, dry_run=True, batch_size=2, **rotation_scope,
            )
            self.assertGreater(resumed_inventory["pending_total"], 0)
            rotation = self.main.metadata_store.rotate_all_envelopes(
                self.main.security, batch_size=2, **rotation_scope,
            )
            self.assertEqual(rotation["status"], "rotated")
            self.assertEqual(rotation["key_version"], 2)
            self.assertEqual(rotation["remaining"], {"paper": 0, "source": 0, "question": 0, "attempt": 0})
            rotated_secure_metadata = self.main.metadata_store.get(paper_id)["metadata"]
            self.assertEqual(rotated_secure_metadata["key_version"], 2)
            self.assertEqual(self.main.security.decrypt_pdf(secure_package, rotated_secure_metadata),
                             secure_pdf_plaintext)
            self.assertTrue(self.main.security.verify_package(secure_package, rotated_secure_metadata)["valid"])
            with self.TestClient(self.main.app) as client:
                rotated_questions = client.get(f"/api/question-bank/{bank_id}/questions")
                rotated_source = client.get(f"/api/question-bank/{bank_id}/source")
                rotated_paper = client.get(f"/api/exam/generated-papers/{paper_id}")
            self.assertEqual(rotated_questions.status_code, 200, rotated_questions.text)
            self.assertEqual(rotated_source.content, pptx_bytes)
            self.assertEqual(rotated_paper.status_code, 200, rotated_paper.text)
            with connect_database() as conn:
                versions = conn.execute(
                    """SELECT DISTINCT source_security_metadata->>'key_version'
                       FROM question_banks WHERE bank_id=ANY(%s)""", (bank_ids,)
                ).fetchall()
                self.assertEqual({row[0] for row in versions}, {"2"})

            local_actor_hash = hashlib.sha256(b"local-db-integration").hexdigest()
            token = create_access_token(0, "local-db-integration", "CONTROLLER",
                auth_ip_hash=self.main.auth_ip_hash("127.0.0.1"), actor_hash=local_actor_hash, risk_level="low")
            authorization = {"Authorization": f"Bearer {token}"}
            for restart_number in range(2):
                port = self._free_port()
                process = subprocess.Popen(
                    [sys.executable, "-c", self._test_server_bootstrap(), "--", str(port)],
                    cwd=Path(__file__).resolve().parents[1],
                    env={**os.environ, "SECURITY_KEY_PROVIDER": "kms"},
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                server_processes.append(process)
                try:
                    response = self._get_after_ready(f"http://127.0.0.1:{port}/api/exam/generated-papers/{paper_id}", authorization, process)
                    self.assertEqual(response["paper_id"], paper_id)
                    self.assertEqual(response["blueprint"], record["blueprint"])
                    self.assertEqual(set(response["selected_question_ids"]), selected_ids)
                    self.assertEqual({q["bloom_level"] for q in response["questions"]}, {"Understand", "Apply"})
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                    server_processes.remove(process)
                if restart_number == 0:
                    # Emulate a fresh backend worker with empty in-process caches.
                    self.main.question_banks.clear()

        finally:
            for process in server_processes:
                process.terminate()
                process.wait(timeout=15)
            self.main.audit.record = original_audit
            self.main.bloom_classifier = original_classifier
            self.main.app.dependency_overrides.pop(self.main.require_master_admin, None)
            self.main.app.dependency_overrides.pop(self.main.get_current_user, None)
            with connect_database() as conn:
                own_banks = conn.execute(
                    "SELECT bank_id, source_path FROM question_banks WHERE filename = ANY(%s)",
                    ([fixture_filename, fixture_pdf_filename],),
                ).fetchall()
                for own_bank_id, own_source_path in own_banks:
                    if own_bank_id not in bank_ids:
                        bank_ids.append(own_bank_id)
                    if own_source_path not in source_paths:
                        source_paths.append(own_source_path)
                if paper_id:
                    conn.execute("DELETE FROM secure_papers WHERE paper_id=%s", (paper_id,))
                    conn.execute("DELETE FROM generated_papers WHERE paper_id=%s", (paper_id,))
                for fixture_bank_id in bank_ids:
                    conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (fixture_bank_id,))
                    conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (fixture_bank_id,))
                    conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (fixture_bank_id,))
                conn.commit()
            for source_path in source_paths:
                if source_path.startswith("local://"):
                    try:
                        self.main.object_storage.delete(source_path.split("/encrypted-papers/", 1)[1])
                    except (ValueError, IndexError):
                        pass

    def test_upload_hold_manual_approval_and_bloom_generation_persists_encrypted_question(self):
        from app.services.database import connect_database
        from pptx import Presentation

        actor = {"sub": "0", "username": "local-manual-review-fixture", "role": "CONTROLLER", "center_id": None}
        self.main.app.dependency_overrides[self.main.require_master_admin] = lambda: actor
        original_classifier = self.main.bloom_classifier
        original_audit = self.main.audit.record

        class HeldClassifier:
            async def classify_question(self, _question):
                return {"status": "HELD", "classification": {}, "verification": {},
                        "validation": {"decision": "HELD"},
                        "hold_reason": "GEMINI_API_KEY is not configured.", "attempts": [], "events": [],
                        "classifier_model": None, "verifier_model": None}

        self.main.bloom_classifier = HeldClassifier()
        self.main.audit.record = lambda _event: {"recorded": False, "mode": "integration-test"}
        filename = f"suraksh-manual-review-{uuid4().hex}.pptx"
        bank_id = paper_id = None
        source_path = None
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        box = slide.shapes.add_textbox(100, 100, 8000000, 6000000)
        question_text = "Explain how a linear equation is solved."
        box.text = f"Unit 1: Algebra\n1. {question_text}"
        with tempfile.NamedTemporaryFile(suffix=".pptx") as temporary:
            presentation.save(temporary.name)
            temporary.seek(0)
            content = temporary.read()
        try:
            with patch.object(self.main.audit, "record_local"):
                with self.TestClient(self.main.app) as client:
                    uploaded = client.post("/api/question-bank/upload",
                        files={"file": (filename, content,
                                "application/vnd.openxmlformats-officedocument.presentationml.presentation")})
                    self.assertEqual(uploaded.status_code, 200, uploaded.text)
                    uploaded_bank = uploaded.json()
                    bank_id = uploaded_bank["bank_id"]
                    self.assertEqual(uploaded_bank["question_count"], 1)
                    self.assertEqual(uploaded_bank["held_count"], 1)
                    self.assertIsNone(uploaded_bank["questions"][0]["bloom_level"])
                    extracted_question = uploaded_bank["questions"][0]
                    question_id = extracted_question["question_id"]

                    approved = client.post(
                        f"/api/question-bank/{bank_id}/questions/{question_id}/review-approve",
                        json={"bloom_level": "Understand", "topic": "Algebra",
                              "evidence": ["Explain how a linear equation is solved"],
                              "note": "The question asks the student to explain a solving process."},
                    )
                    self.assertEqual(approved.status_code, 200, approved.text)
                    self.assertEqual(approved.json()["question"]["classification_status"], "APPROVED")
                    self.assertEqual(approved.json()["question"]["bloom_level"], "Understand")
                    self.assertEqual(approved.json()["question"]["verification_status"], "MANUAL_REVIEW_APPROVED")

                    generated = client.post("/api/exam/generate", json={
                        "bank_id": bank_id, "number_of_questions": 1,
                        "exam_name": "Manual review integration", "topics": ["Algebra"],
                        "bloom_distribution": {"Understand": 1},
                    })
                    self.assertEqual(generated.status_code, 200, generated.text)
                    paper_id = generated.json()["paper_id"]
                    self.assertEqual(generated.json()["questions"][0]["question_id"], question_id)
                    persisted = client.get(f"/api/exam/generated-papers/{paper_id}")
                    self.assertEqual(persisted.status_code, 200, persisted.text)
                    self.assertEqual(persisted.json()["questions"][0]["text"], extracted_question["text"])

            with connect_database() as conn:
                status, level, topic, ciphertext, security_metadata = conn.execute(
                    """SELECT classification_status,bloom_level,topic,content_ciphertext,content_security_metadata
                       FROM question_bank_questions WHERE bank_id=%s AND question_id=%s""",
                    (bank_id, question_id),
                ).fetchone()
                self.assertEqual((status, level, topic), ("APPROVED", "Understand", "Algebra"))
                self.assertIsNotNone(ciphertext)
                self.assertIsNotNone(security_metadata)
                self.assertNotIn(extracted_question["text"].encode(), bytes(ciphertext))
                source_path = conn.execute("SELECT source_path FROM question_banks WHERE bank_id=%s", (bank_id,)).fetchone()[0]
        finally:
            self.main.bloom_classifier = original_classifier
            self.main.audit.record = original_audit
            self.main.app.dependency_overrides.pop(self.main.require_master_admin, None)
            if bank_id:
                self.main.question_banks.pop(bank_id, None)
                with connect_database() as conn:
                    if paper_id:
                        conn.execute("DELETE FROM generated_papers WHERE paper_id=%s", (paper_id,))
                    conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (bank_id,))
                    conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (bank_id,))
                    conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (bank_id,))
                    conn.commit()
                if source_path and source_path.startswith("local://"):
                    self.main.object_storage.delete(source_path.split("/encrypted-papers/", 1)[1])

    def test_explicit_legacy_content_migration_encrypts_question_and_attempt_payloads(self):
        from app.services.database import connect_database
        from app.migrate_question_bank_content import inspect, migrate

        bank_id = f"legacy-content-{uuid4().hex}"
        question_id = f"legacy-question-{uuid4().hex}"
        question_text = "Explain this migration-only fixture question."
        attempt_text = "private classification evidence fixture"
        try:
            with connect_database() as conn:
                conn.execute(
                    """INSERT INTO question_banks
                       (bank_id, owner_center_id, filename, source_path, source_sha256, question_count)
                       VALUES (%s, NULL, %s, %s, %s, 1)""",
                    (bank_id, "legacy-fixture.pdf", "legacy-fixture-only", "a" * 64),
                )
                conn.execute(
                    """INSERT INTO question_bank_questions
                       (question_id, bank_id, ordinal, source_number, question_text, formatted, topic)
                       VALUES (%s, %s, 1, 1, %s, %s::jsonb, 'Test topic')""",
                    (question_id, bank_id, question_text,
                     json.dumps({"question": question_text, "options": [{"text": attempt_text}]})),
                )
                conn.execute(
                    """INSERT INTO question_classification_attempts
                       (bank_id, question_id, attempt_type, attempt_number, result, validation_errors, error)
                       VALUES (%s, %s, 'CLASSIFIER', 1, %s::jsonb, %s::jsonb, %s)""",
                    (bank_id, question_id, json.dumps({"evidence": attempt_text}),
                     json.dumps([attempt_text]), attempt_text),
                )
                conn.commit()

            before = inspect([bank_id])
            self.assertEqual(before["question_legacy"], 1)
            self.assertEqual(before["attempt_legacy"], 1)
            self.assertEqual(inspect([bank_id])["question_encrypted"], 0)  # dry-run did not write

            changed = migrate(self.main.security, [bank_id])
            self.assertEqual(changed, {"questions_migrated": 1, "attempts_migrated": 1})
            after = inspect([bank_id])
            self.assertEqual(after["question_encrypted"], 1)
            self.assertEqual(after["attempt_encrypted"], 1)
            with connect_database() as conn:
                q = conn.execute(
                    """SELECT question_text, formatted, explanation, evidence, content_ciphertext,
                              content_security_metadata FROM question_bank_questions WHERE question_id=%s""",
                    (question_id,),
                ).fetchone()
                attempt = conn.execute(
                    """SELECT result, validation_errors, error, result_record_id, result_ciphertext,
                              result_security_metadata FROM question_classification_attempts WHERE question_id=%s""",
                    (question_id,),
                ).fetchone()
            self.assertEqual(q[:4], ("", {}, None, []))
            self.assertNotIn(question_text.encode(), bytes(q[4]))
            decrypted_q = self.main.security.decrypt_database_content(
                bytes(q[4]), f"question:{bank_id}:{question_id}", q[5])
            self.assertEqual(decrypted_q["text"], question_text)
            self.assertEqual(attempt[:3], (None, [], None))
            self.assertNotIn(attempt_text.encode(), bytes(attempt[4]))
            decrypted_attempt = self.main.security.decrypt_database_content(
                bytes(attempt[4]), f"attempt:{attempt[3]}", attempt[5])
            self.assertEqual(decrypted_attempt["result"]["evidence"], attempt_text)
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM question_classification_attempts WHERE bank_id=%s", (bank_id,))
                conn.execute("DELETE FROM question_bank_questions WHERE bank_id=%s", (bank_id,))
                conn.execute("DELETE FROM question_banks WHERE bank_id=%s", (bank_id,))
                conn.commit()

    def test_login_risk_events_and_temporary_lockout_persist_in_local_postgresql(self):
        from app.services.database import connect_database
        from app.services.auth import hash_password

        username = f"risk-integration-{uuid4().hex}"
        actor_hash = hashlib.sha256(username.casefold().encode("utf-8")).hexdigest()
        user_id = None
        with connect_database() as conn:
            user_id = conn.execute(
                """INSERT INTO users (username, password_hash, role, center_id, is_active, face_embedding)
                   VALUES (%s, %s, 'CONTROLLER', NULL, TRUE, %s::jsonb) RETURNING id""",
                (username, hash_password("Local-only-test-password"), json.dumps([0.0] * 128)),
            ).fetchone()[0]
            conn.commit()

        client = self.TestClient(self.main.app, client=("127.0.0.1", 54323))
        original_liveness = self.main.check_liveness
        original_encode = self.main.encode_face
        original_compare = self.main.compare_faces
        try:
            with patch.object(self.main.audit, "record_local"), \
                 patch.object(self.main, "check_liveness", return_value={"live": True, "movement_score": 5.0}), \
                 patch.object(self.main, "encode_face", return_value=[0.0] * 128), \
                 patch.object(self.main, "compare_faces", return_value={"matched": True, "distance": 0.1}):
                failed = client.post("/api/auth/login", json={"username": username, "password": "wrong"})
                self.assertEqual(failed.status_code, 401)
                login = client.post("/api/auth/login", json={"username": username, "password": "Local-only-test-password"})
                self.assertEqual(login.status_code, 200, login.text)
                preauth = login.json()["pre_auth_token"]
                face_headers = {"Authorization": f"Bearer {preauth}"}
                liveness = client.post("/api/face/liveness", headers=face_headers,
                    files=[("files", (f"frame-{i}.jpg", b"mock-camera-frame", "image/jpeg")) for i in range(3)])
                self.assertEqual(liveness.status_code, 200, liveness.text)
                verified = client.post("/api/face/verify", headers=face_headers,
                    files={"file": ("face.jpg", b"mock-camera-frame", "image/jpeg")})
                self.assertEqual(verified.status_code, 200, verified.text)
                access = verified.json()["access_token"]
                self.assertEqual(client.get("/api/auth/me", headers={"Authorization": f"Bearer {access}"}).status_code, 200)
                with connect_database() as conn:
                    rows = conn.execute(
                        """SELECT outcome, risk_score, risk_level, trusted_location_hash
                           FROM login_risk_events WHERE actor_hash=%s ORDER BY event_id""",
                        (actor_hash,),
                    ).fetchall()
                self.assertEqual([row[0] for row in rows], ["FAILURE", "SUCCESS"])
                self.assertEqual(rows[-1][1:3], (12, "low"))
                self.assertIsNone(rows[-1][3])
        finally:
            self.main.check_liveness = original_liveness
            self.main.encode_face = original_encode
            self.main.compare_faces = original_compare
            with connect_database() as conn:
                conn.execute("DELETE FROM login_risk_events WHERE actor_hash=%s", (actor_hash,))
                conn.execute("DELETE FROM login_risk_locks WHERE actor_hash=%s", (actor_hash,))
                bucket_hashes = [self._rate_bucket(actor_hash, "127.0.0.1")]
                bucket_hashes.extend((self._rate_bucket(f"liveness:{user_id}", "127.0.0.1"),
                                      self._rate_bucket(f"verify:{user_id}", "127.0.0.1")))
                conn.execute("DELETE FROM auth_rate_limit_buckets WHERE bucket_hash = ANY(%s)", (bucket_hashes,))
                conn.execute("DELETE FROM users WHERE id=%s", (user_id,))
                conn.commit()

    def test_high_risk_lockout_expires_and_allows_recovery(self):
        from app.services.database import connect_database

        username = f"risk-lockout-{uuid4().hex}"
        actor_hash = hashlib.sha256(username.casefold().encode("utf-8")).hexdigest()
        user_id = None
        with connect_database() as conn:
            user_id = conn.execute(
                "INSERT INTO users (username, password_hash, role, center_id, is_active) VALUES (%s, 'test-hash', 'CONTROLLER', NULL, TRUE) RETURNING id",
                (username,),
            ).fetchone()[0]
            conn.commit()

        client = self.TestClient(self.main.app, client=("127.0.0.1", 54324))
        try:
            with patch.object(self.main.audit, "record_local"), \
                 patch.object(self.main, "verify_password", side_effect=lambda password, _stored: password == "correct"):
                for _ in range(5):
                    failed = client.post("/api/auth/login", json={"username": username, "password": "wrong"})
                    self.assertEqual(failed.status_code, 401)
                blocked = client.post("/api/auth/login", json={"username": username, "password": "correct"})
                self.assertEqual(blocked.status_code, 429)
                with connect_database() as conn:
                    lock = conn.execute("SELECT locked_until, risk_level FROM login_risk_locks WHERE actor_hash=%s", (actor_hash,)).fetchone()
                self.assertIsNotNone(lock)
                self.assertEqual(lock[1], "HIGH")

                # Advance only this fixture's lock and attempts to emulate expiry.
                with connect_database() as conn:
                    conn.execute("UPDATE login_risk_locks SET locked_until=NOW()-INTERVAL '1 second' WHERE actor_hash=%s", (actor_hash,))
                    conn.execute("UPDATE login_risk_events SET created_at=NOW()-INTERVAL '16 minutes' WHERE actor_hash=%s", (actor_hash,))
                    conn.commit()
                recovered = client.post("/api/auth/login", json={"username": username, "password": "correct"})
                self.assertEqual(recovered.status_code, 200, recovered.text)
                self.assertEqual(recovered.json()["user"]["risk_level"], "low")
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM login_risk_events WHERE actor_hash=%s", (actor_hash,))
                conn.execute("DELETE FROM login_risk_locks WHERE actor_hash=%s", (actor_hash,))
                conn.execute("DELETE FROM auth_rate_limit_buckets WHERE bucket_hash=%s", (self._rate_bucket(actor_hash, "127.0.0.1"),))
                conn.execute("DELETE FROM users WHERE id=%s", (user_id,))
                conn.commit()

    def test_postgresql_rate_limit_is_shared_across_limiter_instances(self):
        from app.services.database import connect_database
        from app.services.rate_limit import DatabaseSlidingWindowRateLimiter

        bucket_hash = hashlib.sha256(f"integration-rate-limit-{uuid4().hex}".encode()).hexdigest()
        first_worker = DatabaseSlidingWindowRateLimiter()
        second_worker = DatabaseSlidingWindowRateLimiter()
        try:
            self.assertTrue(first_worker.allow(bucket_hash, 2, 60))
            self.assertTrue(second_worker.allow(bucket_hash, 2, 60))
            self.assertFalse(first_worker.allow(bucket_hash, 2, 60))
        finally:
            with connect_database() as conn:
                conn.execute("DELETE FROM auth_rate_limit_buckets WHERE bucket_hash=%s", (bucket_hash,))
                conn.commit()

    @staticmethod
    def _rate_bucket(identity, ip_address):
        return hashlib.sha256(f"{identity}|{ip_address}".encode("utf-8")).hexdigest()

    @staticmethod
    def _free_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            return sock.getsockname()[1]

    @staticmethod
    def _test_server_bootstrap():
        return """import sys
from app.services import security
class ExplicitIntegrationTestKeyProvider:
    test_only = True
    key_wrap_algorithm = "AES-256-GCM-TEST-WRAP"
    signature_algorithm = "TEST-ONLY"
    active_wrapping_key_version = 1
    @staticmethod
    def _key(version):
        return __import__("hashlib").sha256(f"Suraksh local integration only wrapping key v{version}".encode()).digest()
    def ensure_keys(self):
        pass
    def wrap_data_key(self, key, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        import secrets
        version = int(key_version or self.active_wrapping_key_version)
        nonce = secrets.token_bytes(12)
        return nonce + AESGCM(self._key(version)).encrypt(nonce, key, f"integration-test-wrap:{version}".encode())
    def unwrap_data_key(self, wrapped, key_version=None):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        version = int(key_version or self.active_wrapping_key_version)
        return AESGCM(self._key(version)).decrypt(wrapped[:12], wrapped[12:], f"integration-test-wrap:{version}".encode())
    @staticmethod
    def sign_digest(digest):
        import hmac, hashlib
        return hmac.new(b"integration-only-signing-key", digest, hashlib.sha256).digest()
    @staticmethod
    def verify_digest(signature, digest):
        import hmac
        if not hmac.compare_digest(signature, ExplicitIntegrationTestKeyProvider.sign_digest(digest)):
            raise ValueError("Test signature mismatch")
security.create_key_provider = lambda *args, **kwargs: ExplicitIntegrationTestKeyProvider()
import uvicorn
uvicorn.run('app.main:app', host='127.0.0.1', port=int(sys.argv[-1]), log_level='error')
"""

    @staticmethod
    def _get_after_ready(url, headers, process):
        deadline = time.time() + 180
        last_error = None
        while time.time() < deadline:
            if process.poll() is not None:
                raise AssertionError("Backend process exited before serving retrieval request.")
            try:
                request = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(request, timeout=5) as response:
                    import json
                    return json.loads(response.read())
            except (urllib.error.URLError, TimeoutError) as exc:
                last_error = exc
                time.sleep(0.5)
        raise AssertionError(f"Restarted backend did not serve retrieval in time: {last_error}")


if __name__ == "__main__":
    unittest.main()
