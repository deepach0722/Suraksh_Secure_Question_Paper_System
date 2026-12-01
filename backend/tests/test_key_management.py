import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.services.security import DevelopmentKeyProvider, KmsKeyProvider, SecurityManager


class RecordingAudit:
    def __init__(self):
        self.events = []

    def record(self, event):
        self.events.append(event)


class FakeMetadataDatabase:
    def __init__(self, rows):
        self.rows = rows
        self.updates = []

    def __enter__(self): return self
    def __exit__(self, *_): return False
    def execute(self, sql, params=None):
        if "SELECT paper_id, metadata FROM secure_papers" in sql:
            return type("Result", (), {"fetchall": lambda _: self.rows})()
        self.updates.append((sql, params))
        return type("Result", (), {})()


class KeyManagementTests(unittest.TestCase):
    def make_manager(self, directory):
        provider = DevelopmentKeyProvider(directory, b"unit-test-key-provider-secret")
        return SecurityManager(directory, provider), provider

    def test_rsa_and_ecdsa_private_files_are_encrypted_and_restricted(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, provider = self.make_manager(directory)
            for filename in ("rsa_private.enc", "ecdsa_private.enc"):
                path = Path(directory) / filename
                content = path.read_bytes()
                self.assertTrue(content.startswith(b"SDK1"))
                self.assertNotIn(b"PRIVATE KEY", content)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                if hasattr(os, "getuid"):
                    self.assertEqual(path.stat().st_uid, os.getuid())
            self.assertEqual(provider.load_rsa_private().key_size, 4096)
            self.assertEqual(provider.load_ecdsa_private().curve.name, "secp256r1")

    def test_ecdsa_sign_and_verify_continue_working(self):
        with tempfile.TemporaryDirectory() as directory:
            _, provider = self.make_manager(directory)
            message = b"paper metadata digest"
            signature = provider.sign_digest(message)
            self.assertIsNone(provider.verify_digest(signature, message))
            with self.assertRaises(Exception):
                provider.verify_digest(signature, b"different digest")

    def test_envelope_uses_unique_aes_256_keys_and_metadata_has_only_wrapped_key(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.make_manager(directory)
            first_pdf, first_metadata = manager.secure_pdf(b"pdf-one", "paper-one", {})
            second_pdf, second_metadata = manager.secure_pdf(b"pdf-two", "paper-two", {})
            wrapped_first = __import__("base64").b64decode(first_metadata["encrypted_aes_key"])
            wrapped_second = __import__("base64").b64decode(second_metadata["encrypted_aes_key"])
            self.assertEqual(first_metadata["key_version"], 1)
            self.assertNotEqual(wrapped_first, wrapped_second)
            self.assertNotEqual(first_pdf, second_pdf)
            self.assertEqual(manager.decrypt_pdf(first_pdf, first_metadata), b"pdf-one")
            self.assertEqual(manager.decrypt_pdf(second_pdf, second_metadata), b"pdf-two")
            self.assertNotIn('"data_key":', json.dumps(first_metadata).lower())
            self.assertEqual(len(wrapped_first), 512)  # RSA-4096 ciphertext, not a 32-byte AES key.
            self.assertEqual(len(manager.provider.unwrap_data_key(wrapped_first, 1)), 32)

    def test_question_bank_sources_encrypt_decrypt_unique_keys_and_detect_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.make_manager(directory)
            original = b"original PDF or PPTX bytes"
            digest = __import__("hashlib").sha256(original).hexdigest()
            encrypted, metadata = manager.encrypt_source_file(original, "bank-a", digest)
            encrypted_two, metadata_two = manager.encrypt_source_file(original, "bank-b", digest)
            self.assertNotEqual(metadata["encrypted_aes_key"], metadata_two["encrypted_aes_key"])
            unwrap = manager.provider.unwrap_data_key
            first_key = unwrap(__import__("base64").b64decode(metadata["encrypted_aes_key"]), metadata["key_version"])
            second_key = unwrap(__import__("base64").b64decode(metadata_two["encrypted_aes_key"]), metadata_two["key_version"])
            self.assertNotEqual(first_key, second_key)
            self.assertEqual(manager.decrypt_source_file(encrypted, "bank-a", metadata), original)
            self.assertNotIn("data_key", json.dumps(metadata).lower())
            with self.assertRaisesRegex(ValueError, "integrity"):
                manager.decrypt_source_file(encrypted + b"x", "bank-a", metadata)
            with self.assertRaises(Exception):
                manager.decrypt_source_file(encrypted, "bank-b", metadata)
            wrong_manager, _ = self.make_manager(str(Path(directory) / "wrong-keyring"))
            with self.assertRaises(Exception):
                wrong_manager.decrypt_source_file(encrypted, "bank-a", metadata)

    def test_question_bank_source_rejects_wrong_original_hash_before_encryption(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.make_manager(directory)
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                manager.encrypt_source_file(b"source", "bank", "0" * 64)

    def test_question_content_envelope_authenticates_context_and_ciphertext(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.make_manager(directory)
            payload = {"text": "Explain evaporation.", "formatted": {"options": []},
                       "evidence": ["Explain evaporation"], "marks": 3}
            encrypted, metadata = manager.encrypt_database_content(payload, "question:bank-1:q-1")
            self.assertEqual(manager.decrypt_database_content(encrypted, "question:bank-1:q-1", metadata), payload)
            self.assertNotIn(b"Explain evaporation", encrypted)
            self.assertNotIn("data_key", json.dumps(metadata).lower())
            with self.assertRaisesRegex(ValueError, "integrity"):
                manager.decrypt_database_content(encrypted + b"x", "question:bank-1:q-1", metadata)
            with self.assertRaises(Exception):
                manager.decrypt_database_content(encrypted, "question:bank-1:q-2", metadata)

    def test_interrupted_encrypted_object_write_keeps_existing_object_and_cleans_partial_file(self):
        from app.services.storage import SecureObjectStorage

        with tempfile.TemporaryDirectory() as directory:
            storage = SecureObjectStorage.__new__(SecureObjectStorage)
            storage.local_mode = True
            storage.bucket = "test-only"
            storage.local_root = Path(directory).resolve()
            object_name = "question-banks/bank.pdf.enc"
            object_path = storage._local_path(object_name)
            object_path.parent.mkdir(parents=True)
            object_path.write_bytes(b"previous ciphertext")
            with patch("app.services.storage.os.replace", side_effect=OSError("simulated interruption")):
                with self.assertRaisesRegex(OSError, "simulated interruption"):
                    storage.put(object_name, b"new ciphertext")
            self.assertEqual(object_path.read_bytes(), b"previous ciphertext")
            self.assertEqual(list(object_path.parent.iterdir()), [object_path])

    def test_rotation_rewraps_dek_and_old_paper_remains_decryptable(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, provider = self.make_manager(directory)
            encrypted_pdf, metadata = manager.secure_pdf(b"old paper bytes", "paper-old", {})
            old_wrapped = metadata["encrypted_aes_key"]
            version = provider.rotate_wrapping_key()
            updated = manager.rewrap_metadata(metadata, version)
            self.assertEqual(version, 2)
            self.assertEqual(updated["key_version"], 2)
            self.assertNotEqual(updated["encrypted_aes_key"], old_wrapped)
            self.assertEqual(manager.decrypt_pdf(encrypted_pdf, updated), b"old paper bytes")
            tampered = dict(updated, encrypted_aes_key=metadata["encrypted_aes_key"])
            self.assertFalse(manager.verify_package(encrypted_pdf, tampered)["valid"])
            # Old keys remain retained for recovery and papers not yet rewrapped.
            self.assertEqual(manager.decrypt_pdf(encrypted_pdf, metadata), b"old paper bytes")
            self.assertTrue((Path(directory) / "rsa_private.enc").exists())
            self.assertTrue((Path(directory) / "rsa_private_v2.enc").exists())

    def test_rotation_rewraps_source_and_question_envelopes_without_changing_ciphertext(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, provider = self.make_manager(directory)
            source_plaintext = b"question-bank source bytes"
            source_ciphertext, source_metadata = manager.encrypt_source_file(
                source_plaintext, "bank-rotate", __import__("hashlib").sha256(source_plaintext).hexdigest()
            )
            question_plaintext = {"text": "Confidential question", "topic": "Algebra"}
            question_ciphertext, question_metadata = manager.encrypt_database_content(
                question_plaintext, "question:bank-rotate:q1"
            )
            version = provider.rotate_wrapping_key()
            rotated_source = manager.rewrap_envelope_metadata(source_metadata, version)
            rotated_question = manager.rewrap_envelope_metadata(question_metadata, version)
            self.assertEqual(rotated_source["key_version"], 2)
            self.assertEqual(rotated_question["key_version"], 2)
            self.assertEqual(rotated_source["nonce"], source_metadata["nonce"])
            self.assertEqual(rotated_question["nonce"], question_metadata["nonce"])
            self.assertEqual(manager.decrypt_source_file(source_ciphertext, "bank-rotate", rotated_source), source_plaintext)
            self.assertEqual(manager.decrypt_database_content(
                question_ciphertext, "question:bank-rotate:q1", rotated_question
            ), question_plaintext)
            self.assertEqual(manager.decrypt_source_file(source_ciphertext, "bank-rotate", source_metadata), source_plaintext)

    def test_restart_loads_versions_and_active_key_from_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, provider = self.make_manager(directory)
            encrypted_pdf, metadata = manager.secure_pdf(b"persisted", "paper", {})
            provider.rotate_wrapping_key()
            restarted, restarted_provider = self.make_manager(directory)
            self.assertEqual(restarted_provider.active_wrapping_key_version, 2)
            self.assertEqual(restarted.decrypt_pdf(encrypted_pdf, metadata), b"persisted")

    def test_tampered_keyring_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            _, provider = self.make_manager(directory)
            provider.rotate_wrapping_key()
            manifest_path = Path(directory) / "keyring.json"
            content = json.loads(manifest_path.read_text())
            content["active_rsa_version"] = 1
            manifest_path.write_text(json.dumps(content))
            with self.assertRaisesRegex(RuntimeError, "manifest is invalid"):
                DevelopmentKeyProvider(directory, b"unit-test-key-provider-secret").ensure_keys()

    def test_legacy_paper_without_pdf_hash_metadata_can_be_rewrapped(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, provider = self.make_manager(directory)
            encrypted_pdf, metadata = manager.secure_pdf(b"legacy metadata paper", "legacy-paper", {})
            legacy = dict(metadata)
            for name in ("pdf_sha256_hash", "pdf_keccak256_hash", "wrapped_key_sha256", "key_version"):
                legacy.pop(name, None)
            legacy["signed_payload_hash"] = legacy["sha256_hash"]
            legacy["ecdsa_signature"] = __import__("base64").b64encode(
                provider.sign_digest(bytes.fromhex(legacy["sha256_hash"]))
            ).decode()
            self.assertTrue(manager.verify_package(encrypted_pdf, legacy)["valid"])
            version = provider.rotate_wrapping_key()
            rewrapped = manager.rewrap_metadata(legacy, version)
            self.assertEqual(manager.decrypt_pdf(encrypted_pdf, rewrapped), b"legacy metadata paper")

    def test_database_rotation_rewraps_metadata_in_one_transactional_operation(self):
        from app.services.metadata import MetadataStore

        with tempfile.TemporaryDirectory() as directory:
            manager, provider = self.make_manager(directory)
            encrypted_pdf, metadata = manager.secure_pdf(b"stored paper", "stored-paper", {})
            next_version = provider.rotate_wrapping_key()
            database = FakeMetadataDatabase([("stored-paper", metadata)])
            store = MetadataStore.__new__(MetadataStore)
            store.use_postgres = True
            with patch("app.services.metadata.connect_database", return_value=database):
                changed = store.rewrap_all_data_keys(manager, next_version)
            self.assertEqual(changed, 1)
            self.assertEqual(len(database.updates), 2)
            secured_metadata = __import__("json").loads(database.updates[0][1][0])
            self.assertEqual(secured_metadata["key_version"], next_version)
            self.assertEqual(manager.decrypt_pdf(encrypted_pdf, secured_metadata), b"stored paper")

    def test_recovery_requires_authorizer_and_audits_without_returning_dek(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.make_manager(directory)
            encrypted_pdf, metadata = manager.secure_pdf(b"recovery bytes", "paper-recovery", {})
            audit = RecordingAudit()
            principal = {"sub": "controller-1", "role": "CONTROLLER"}
            with self.assertRaises(PermissionError):
                manager.recover_paper(encrypted_pdf, metadata, principal=principal,
                                      authorizer=lambda _user, _paper: False, audit=audit)
            self.assertEqual(audit.events, [])
            recovered_pdf = manager.recover_paper(encrypted_pdf, metadata, principal=principal,
                                                  authorizer=lambda user, paper: user["role"] == "CONTROLLER" and paper == "paper-recovery",
                                                  audit=audit)
            self.assertEqual(recovered_pdf, b"recovery bytes")
            self.assertEqual(audit.events[0]["event"], "PAPER_KEY_RECOVERY_SUCCEEDED")
            self.assertNotIn("data_key", json.dumps(audit.events[0]))

    def test_unknown_or_wrong_key_version_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            manager, _ = self.make_manager(directory)
            encrypted_pdf, metadata = manager.secure_pdf(b"pdf", "paper", {})
            broken = dict(metadata, key_version=99)
            with self.assertRaises(ValueError):
                manager.decrypt_pdf(encrypted_pdf, broken)

    def test_overly_broad_private_key_permissions_are_repaired_before_load(self):
        with tempfile.TemporaryDirectory() as directory:
            _, provider = self.make_manager(directory)
            path = Path(directory) / "rsa_private.enc"
            path.chmod(0o644)
            provider.load_rsa_private(1)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_private_key_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as other:
            _, provider = self.make_manager(directory)
            key_path = Path(directory) / "rsa_private.enc"
            external_path = Path(other) / "linked-key"
            key_path.rename(external_path)
            key_path.symlink_to(external_path)
            with self.assertRaisesRegex(RuntimeError, "symbolic link"):
                provider.load_rsa_private(1)

    def test_missing_kms_configuration_fails_closed_without_local_fallback(self):
        provider = KmsKeyProvider()
        for operation in (provider.ensure_keys, provider.rotate_wrapping_key,
                          lambda: provider.wrap_data_key(b"x" * 32),
                          lambda: provider.unwrap_data_key(b"wrapped", 1)):
            with self.assertRaisesRegex(RuntimeError, "No KMS/HSM adapter"):
                operation()

    def test_production_cannot_select_development_keys(self):
        from app.services.security import create_key_provider

        with self.assertRaisesRegex(RuntimeError, "Production requires the KMS/HSM provider"):
            create_key_provider("production", "development", b"development-only-secret", "/unused")
        with self.assertRaisesRegex(RuntimeError, "No KMS/HSM adapter"):
            create_key_provider("production", "kms", None, "/unused")


if __name__ == "__main__":
    unittest.main()
