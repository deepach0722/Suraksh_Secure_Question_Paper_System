import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from app.services.security import DevelopmentKeyProvider


class LegacyKeyMigrationTests(unittest.TestCase):
    def test_legacy_key_directory_is_imported_and_originals_are_retained(self):
        with tempfile.TemporaryDirectory() as source, tempfile.TemporaryDirectory() as target:
            source_root = Path(source)
            target_root = Path(target)
            keys = [("ecdsa", ec.generate_private_key(ec.SECP256R1())),
                    ("rsa", rsa.generate_private_key(public_exponent=65537, key_size=2048))]
            for name, key in keys:
                (source_root / f"{name}_private.pem").write_bytes(key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                (source_root / f"{name}_public.pem").write_bytes(key.public_key().public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            provider = DevelopmentKeyProvider(target, b"test-only-development-master-secret", legacy_key_dirs=[source],
                                              allow_legacy_migration=True)
            provider.ensure_keys()
            self.assertTrue((source_root / "ecdsa_private.pem").exists())
            self.assertTrue((source_root / "rsa_private.pem").exists())
            self.assertTrue((target_root / "ecdsa_private.enc").exists())
            self.assertTrue((target_root / "rsa_private.enc").exists())
            for name, original in keys:
                actual = provider.load_ecdsa_private() if name == "ecdsa" else provider.load_rsa_private()
                self.assertEqual(original.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo),
                                 actual.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))

    def test_legacy_private_keys_are_encrypted_and_identity_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keys = [
                ("ecdsa", ec.generate_private_key(ec.SECP256R1())),
                ("rsa", rsa.generate_private_key(public_exponent=65537, key_size=2048)),
            ]
            for name, key in keys:
                (root / f"{name}_private.pem").write_bytes(key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                (root / f"{name}_public.pem").write_bytes(key.public_key().public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            provider = DevelopmentKeyProvider(directory, b"test-only-development-master-secret",
                                              allow_legacy_migration=True)
            provider.ensure_keys()
            for name, original in keys:
                self.assertTrue((root / f"{name}_private.pem").exists())
                self.assertTrue((root / f"{name}_private.enc").read_bytes().startswith(b"SDK1"))
                actual = (provider.load_ecdsa_private() if name == "ecdsa" else provider.load_rsa_private())
                self.assertEqual(original.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo),
                                 actual.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))

    def test_implicit_migration_is_refused_and_originals_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = ec.generate_private_key(ec.SECP256R1())
            private = root / "ecdsa_private.pem"
            private.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            (root / "ecdsa_public.pem").write_bytes(key.public_key().public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            provider = DevelopmentKeyProvider(directory, b"test-only-development-master-secret")
            with self.assertRaisesRegex(RuntimeError, "explicit development migration"):
                provider.ensure_keys()
            self.assertTrue(private.exists())
            self.assertFalse((root / "ecdsa_private.enc").exists())

    def test_explicit_import_is_repeatable_and_preserves_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keys = [("ecdsa", ec.generate_private_key(ec.SECP256R1())),
                    ("rsa", rsa.generate_private_key(public_exponent=65537, key_size=2048))]
            for name, key in keys:
                (root / f"{name}_private.pem").write_bytes(key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                (root / f"{name}_public.pem").write_bytes(key.public_key().public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            secret = b"test-only-development-master-secret"
            first = DevelopmentKeyProvider(directory, secret, allow_legacy_migration=True)
            first.ensure_keys()
            before = {n: (root / f"{n}_private.enc").read_bytes() for n, _ in keys}
            second = DevelopmentKeyProvider(directory, secret)
            second.ensure_keys()
            self.assertEqual(before, {n: (root / f"{n}_private.enc").read_bytes() for n, _ in keys})
            self.assertTrue(all((root / f"{n}_private.pem").exists() for n, _ in keys))
            data_key = bytes(range(32))
            self.assertEqual(first.unwrap_data_key(first.wrap_data_key(data_key)), data_key)
            signature = first.sign_digest(b"migration-test")
            first.verify_digest(signature, b"migration-test")

    def test_interrupted_explicit_import_keeps_all_originals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ecdsa = ec.generate_private_key(ec.SECP256R1())
            rsa_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            for name, key in (("ecdsa", ecdsa), ("rsa", rsa_key)):
                (root / f"{name}_private.pem").write_bytes(key.private_bytes(
                    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                (root / f"{name}_public.pem").write_bytes(key.public_key().public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            provider = DevelopmentKeyProvider(directory, b"test-only-development-master-secret",
                                              allow_legacy_migration=True)
            original_store = provider._store_private
            calls = {"count": 0}
            def interrupt_second_key(path, plaintext, purpose):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise OSError("simulated interruption")
                original_store(path, plaintext, purpose)
            provider._store_private = interrupt_second_key
            with self.assertRaises(OSError):
                provider.ensure_keys()
            self.assertTrue((root / "ecdsa_private.pem").exists())
            self.assertTrue((root / "rsa_private.pem").exists())

    def test_mismatched_public_key_keeps_legacy_private_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            key = ec.generate_private_key(ec.SECP256R1())
            other = ec.generate_private_key(ec.SECP256R1())
            private = root / "ecdsa_private.pem"
            private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            (root / "ecdsa_public.pem").write_bytes(other.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
            provider = DevelopmentKeyProvider(directory, b"test-only-development-master-secret")
            with self.assertRaises(RuntimeError):
                provider.ensure_keys()
            self.assertTrue(private.exists())

    def test_mismatched_legacy_key_does_not_delete_existing_encrypted_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = DevelopmentKeyProvider(directory, b"test-only-development-master-secret")
            legacy_identity = ec.generate_private_key(ec.SECP256R1())
            provider.ensure_keys()
            # Preserve an existing valid encrypted key and public key, then put
            # a different plaintext legacy key beside them.
            original = provider.load_ecdsa_private()
            private_path = root / "ecdsa_private.enc"
            saved = private_path.read_bytes()
            (root / "ecdsa_private.pem").write_bytes(legacy_identity.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            with self.assertRaises(RuntimeError):
                provider.ensure_keys()
            self.assertEqual(private_path.read_bytes(), saved)
            self.assertEqual(provider.load_ecdsa_private().public_key().public_bytes(
                serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo),
                original.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo))


if __name__ == "__main__":
    unittest.main()
