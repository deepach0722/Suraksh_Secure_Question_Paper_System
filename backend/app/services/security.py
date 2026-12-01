"""Cryptographic processing for generated question papers.

Pipeline:
1. Generate a random AES-256 key and nonce.
2. Encrypt the PDF with AES-256-GCM.
3. SHA-256 hash the encrypted package.
4. Sign the hash with an ECDSA P-256 private key.
5. Wrap the AES key with an RSA-4096 public key.

The encrypted payload is self-contained and stores nonce + ciphertext + GCM tag.
Keys are kept outside the encrypted payload. In production, move private keys to a KMS/HSM.
"""

import base64
import hashlib
import hmac
import json
import os
import stat
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


_KECCAK_ROUNDS = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A,
    0x8000000080008000, 0x000000000000808B, 0x0000000080000001,
    0x8000000080008081, 0x8000000000008009, 0x000000000000008A,
    0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
    0x8000000000008003, 0x8000000000008002, 0x8000000000000080,
    0x000000000000800A, 0x800000008000000A, 0x8000000080008081,
    0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)
_KECCAK_ROTATION = (0, 1, 62, 28, 27, 36, 44, 6, 55, 20, 3, 10, 43, 25, 39, 41, 45, 15, 21, 8, 18, 2, 61, 56, 14)
_MASK64 = (1 << 64) - 1


def keccak_256(data: bytes) -> bytes:
    """Return legacy Keccak-256 (suffix 0x01), distinct from SHA3-256."""
    rate = 136
    padded = bytearray(data)
    padded.append(0x01)
    padded.extend(b"\x00" * ((rate - len(padded) % rate) % rate))
    padded[-1] |= 0x80
    state = [0] * 25
    for offset in range(0, len(padded), rate):
        block = padded[offset:offset + rate]
        for i in range(rate // 8):
            state[i] ^= int.from_bytes(block[i * 8:i * 8 + 8], "little")
        for rc in _KECCAK_ROUNDS:
            c = [state[x] ^ state[x + 5] ^ state[x + 10] ^ state[x + 15] ^ state[x + 20] for x in range(5)]
            d = [c[(x - 1) % 5] ^ (((c[(x + 1) % 5] << 1) | (c[(x + 1) % 5] >> 63)) & _MASK64) for x in range(5)]
            for y in range(5):
                for x in range(5):
                    state[x + 5 * y] ^= d[x]
            b = [0] * 25
            for y in range(5):
                for x in range(5):
                    lane = state[x + 5 * y]
                    rot = _KECCAK_ROTATION[x + 5 * y]
                    rotated = lane if rot == 0 else ((lane << rot) | (lane >> (64 - rot))) & _MASK64
                    b[y + 5 * ((2 * x + 3 * y) % 5)] = rotated
            for y in range(5):
                for x in range(5):
                    state[x + 5 * y] = b[x + 5 * y] ^ ((~b[(x + 1) % 5 + 5 * y]) & b[(x + 2) % 5 + 5 * y])
            state[0] ^= rc
    return b"".join(lane.to_bytes(8, "little") for lane in state)[:32]


class SecurityManager:
    def __init__(self, key_dir: str, provider=None):
        self.key_dir = Path(key_dir)
        self.key_dir.mkdir(parents=True, exist_ok=True)
        self.ecdsa_private_path = self.key_dir / "ecdsa_private.pem"
        self.ecdsa_public_path = self.key_dir / "ecdsa_public.pem"
        self.rsa_private_path = self.key_dir / "rsa_private.pem"
        self.rsa_public_path = self.key_dir / "rsa_public.pem"
        if provider is None:
            raise RuntimeError("An explicit key provider is required; implicit local-key fallback is disabled.")
        self.provider = provider
        self._ensure_keys()

    def _ensure_keys(self):
        self.provider.ensure_keys()

    def _load_ecdsa_private(self):
        return self.provider.load_ecdsa_private()

    def _load_ecdsa_public(self):
        return self.provider.load_ecdsa_public()

    def _load_rsa_private(self):
        return self.provider.load_rsa_private()

    def _load_rsa_public(self):
        return self.provider.load_rsa_public()

    def secure_pdf(self, pdf_bytes: bytes, paper_id: str, metadata: dict):
        aes_key = AESGCM.generate_key(bit_length=256)
        nonce = __import__("secrets").token_bytes(12)
        ciphertext = AESGCM(aes_key).encrypt(nonce, pdf_bytes, paper_id.encode())

        encrypted_package = {
            "version": 1,
            "algorithm": "AES-256-GCM",
            "paper_id": paper_id,
            "nonce": base64.b64encode(nonce).decode(),
            "ciphertext": base64.b64encode(ciphertext).decode(),
        }
        encrypted_bytes = json.dumps(encrypted_package, separators=(",", ":")).encode()

        pdf_sha256_hash = hashlib.sha256(pdf_bytes).hexdigest()
        pdf_keccak256_hash = keccak_256(pdf_bytes).hex()
        sha256_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        key_version = self.provider.active_wrapping_key_version
        wrapped_key = self.provider.wrap_data_key(aes_key, key_version=key_version)
        wrapped_key_sha256 = hashlib.sha256(wrapped_key).hexdigest()
        signed_payload_hash = self._signed_metadata_digest(
            paper_id, pdf_sha256_hash, pdf_keccak256_hash, sha256_hash,
            wrapped_key_sha256, key_version,
        )
        signature = self.provider.sign_digest(bytes.fromhex(signed_payload_hash))

        secure_metadata = {
            **metadata,
            "paper_id": paper_id,
            "encryption_algorithm": "AES-256-GCM",
            "key_wrap_algorithm": self.provider.key_wrap_algorithm,
            "key_version": key_version,
            "hash_algorithm": "SHA-256",
            "signature_algorithm": self.provider.signature_algorithm,
            "sha256_hash": sha256_hash,
            "pdf_sha256_hash": pdf_sha256_hash,
            "pdf_keccak256_hash": pdf_keccak256_hash,
            "signed_payload_hash": signed_payload_hash,
            "ecdsa_signature": base64.b64encode(signature).decode(),
            "encrypted_aes_key": base64.b64encode(wrapped_key).decode(),
            "wrapped_key_sha256": wrapped_key_sha256,
            "nonce": base64.b64encode(nonce).decode(),
        }
        return encrypted_bytes, secure_metadata

    def verify_package(self, encrypted_bytes: bytes, metadata: dict):
        actual_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        if actual_hash != metadata.get("sha256_hash"):
            return {"valid": False, "reason": "SHA-256 hash mismatch."}
        try:
            wrapped_hash = metadata.get("wrapped_key_sha256")
            if wrapped_hash:
                actual_wrapped_hash = hashlib.sha256(base64.b64decode(metadata["encrypted_aes_key"], validate=True)).hexdigest()
                if actual_wrapped_hash != wrapped_hash:
                    return {"valid": False, "reason": "Wrapped data-key integrity check failed."}
                digest = self._signed_metadata_digest(
                    metadata["paper_id"], metadata.get("pdf_sha256_hash"),
                    metadata.get("pdf_keccak256_hash"), actual_hash,
                    wrapped_hash, int(metadata.get("key_version", 1)),
                )
            elif metadata.get("pdf_sha256_hash") and metadata.get("pdf_keccak256_hash"):
                # Existing papers predate signing of envelope metadata.
                signed_payload = json.dumps({
                    "paper_id": metadata["paper_id"],
                    "pdf_sha256_hash": metadata["pdf_sha256_hash"],
                    "pdf_keccak256_hash": metadata["pdf_keccak256_hash"],
                    "encrypted_package_sha256": actual_hash,
                }, sort_keys=True, separators=(",", ":")).encode()
                digest = hashlib.sha256(signed_payload).hexdigest()
                if digest != metadata.get("signed_payload_hash"):
                    return {"valid": False, "reason": "Signed metadata digest mismatch."}
            else:  # Preserve verification of existing pre-blueprint packages.
                digest = actual_hash
            self.provider.verify_digest(base64.b64decode(metadata["ecdsa_signature"]), bytes.fromhex(digest))
        except Exception:
            return {"valid": False, "reason": "ECDSA signature verification failed."}
        return {"valid": True, "reason": "Hash and ECDSA signature verified."}

    @staticmethod
    def _signed_metadata_digest(paper_id, pdf_sha256, pdf_keccak256, encrypted_package_sha256,
                                wrapped_key_sha256, key_version):
        signed_payload = json.dumps({
            "paper_id": paper_id,
            "pdf_sha256_hash": pdf_sha256,
            "pdf_keccak256_hash": pdf_keccak256,
            "encrypted_package_sha256": encrypted_package_sha256,
            "wrapped_key_sha256": wrapped_key_sha256,
            "key_version": int(key_version),
        }, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(signed_payload).hexdigest()

    def decrypt_pdf(self, encrypted_bytes: bytes, metadata: dict) -> bytes:
        verification = self.verify_package(encrypted_bytes, metadata)
        if not verification["valid"]:
            raise ValueError(verification["reason"])

        package = json.loads(encrypted_bytes.decode())
        wrapped_key = base64.b64decode(metadata["encrypted_aes_key"])
        aes_key = self.provider.unwrap_data_key(wrapped_key, key_version=metadata.get("key_version", 1))
        nonce = base64.b64decode(package["nonce"])
        ciphertext = base64.b64decode(package["ciphertext"])
        plaintext = AESGCM(aes_key).decrypt(nonce, ciphertext, metadata["paper_id"].encode())
        if metadata.get("pdf_sha256_hash") and hashlib.sha256(plaintext).hexdigest() != metadata["pdf_sha256_hash"]:
            raise ValueError("Original PDF SHA-256 verification failed.")
        if metadata.get("pdf_keccak256_hash") and keccak_256(plaintext).hex() != metadata["pdf_keccak256_hash"]:
            raise ValueError("Original PDF Keccak-256 verification failed.")
        return plaintext

    def encrypt_source_file(self, source_bytes: bytes, source_id: str, original_sha256: str):
        """Encrypt an uploaded question-bank source with a unique AES-256-GCM DEK."""
        if hashlib.sha256(source_bytes).hexdigest() != original_sha256:
            raise ValueError("Source SHA-256 does not match the uploaded bytes.")
        data_key = AESGCM.generate_key(bit_length=256)
        nonce = __import__("secrets").token_bytes(12)
        aad = f"suraksh-question-bank-source:v1:{source_id}".encode()
        ciphertext = AESGCM(data_key).encrypt(nonce, source_bytes, aad)
        key_version = int(self.provider.active_wrapping_key_version)
        wrapped_key = self.provider.wrap_data_key(data_key, key_version=key_version)
        package = {
            "version": 1,
            "algorithm": "AES-256-GCM",
            "source_id": source_id,
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext": base64.b64encode(ciphertext).decode("ascii"),
        }
        encrypted_bytes = json.dumps(package, separators=(",", ":")).encode()
        metadata = {
            "version": 1,
            "encryption_algorithm": "AES-256-GCM",
            "key_wrap_algorithm": self.provider.key_wrap_algorithm,
            "key_version": key_version,
            "encrypted_aes_key": base64.b64encode(wrapped_key).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "source_sha256": original_sha256,
            "ciphertext_sha256": hashlib.sha256(encrypted_bytes).hexdigest(),
        }
        return encrypted_bytes, metadata

    def decrypt_source_file(self, encrypted_bytes: bytes, source_id: str, metadata: dict) -> bytes:
        """Authenticate, unwrap and decrypt one source file in memory."""
        if metadata.get("encryption_algorithm") != "AES-256-GCM":
            raise ValueError("Unsupported source encryption metadata.")
        if not hmac.compare_digest(hashlib.sha256(encrypted_bytes).hexdigest(), str(metadata.get("ciphertext_sha256", ""))):
            raise ValueError("Encrypted source integrity check failed.")
        package = json.loads(encrypted_bytes.decode("utf-8"))
        if package.get("version") != 1 or package.get("algorithm") != "AES-256-GCM" or package.get("source_id") != source_id:
            raise ValueError("Encrypted source metadata does not match the requested source.")
        wrapped_key = base64.b64decode(metadata["encrypted_aes_key"], validate=True)
        nonce = base64.b64decode(package["nonce"], validate=True)
        if not hmac.compare_digest(nonce, base64.b64decode(metadata["nonce"], validate=True)):
            raise ValueError("Encrypted source nonce metadata mismatch.")
        data_key = self.provider.unwrap_data_key(wrapped_key, key_version=int(metadata["key_version"]))
        aad = f"suraksh-question-bank-source:v1:{source_id}".encode()
        plaintext = AESGCM(data_key).decrypt(nonce, base64.b64decode(package["ciphertext"], validate=True), aad)
        if not hmac.compare_digest(hashlib.sha256(plaintext).hexdigest(), str(metadata["source_sha256"])):
            raise ValueError("Original source SHA-256 verification failed.")
        return plaintext

    def encrypt_database_content(self, content: dict, record_id: str):
        """Envelope-encrypt a JSON record for PostgreSQL; the DEK never leaves memory unwrapped."""
        plaintext = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        data_key = AESGCM.generate_key(bit_length=256)
        nonce = __import__("secrets").token_bytes(12)
        aad = f"suraksh-question-bank-content:v1:{record_id}".encode("utf-8")
        ciphertext = AESGCM(data_key).encrypt(nonce, plaintext, aad)
        key_version = int(self.provider.active_wrapping_key_version)
        wrapped_key = self.provider.wrap_data_key(data_key, key_version=key_version)
        metadata = {
            "version": 1,
            "encryption_algorithm": "AES-256-GCM",
            "key_wrap_algorithm": self.provider.key_wrap_algorithm,
            "key_version": key_version,
            "encrypted_aes_key": base64.b64encode(wrapped_key).decode("ascii"),
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ciphertext_sha256": hashlib.sha256(ciphertext).hexdigest(),
        }
        return ciphertext, metadata

    def decrypt_database_content(self, ciphertext: bytes, record_id: str, metadata: dict) -> dict:
        """Verify and decrypt a question-bank content envelope in memory."""
        if metadata.get("encryption_algorithm") != "AES-256-GCM":
            raise ValueError("Unsupported question content encryption metadata.")
        if not hmac.compare_digest(hashlib.sha256(ciphertext).hexdigest(), str(metadata.get("ciphertext_sha256", ""))):
            raise ValueError("Encrypted question content integrity check failed.")
        wrapped_key = base64.b64decode(metadata["encrypted_aes_key"], validate=True)
        nonce = base64.b64decode(metadata["nonce"], validate=True)
        data_key = self.provider.unwrap_data_key(wrapped_key, key_version=int(metadata["key_version"]))
        aad = f"suraksh-question-bank-content:v1:{record_id}".encode("utf-8")
        plaintext = AESGCM(data_key).decrypt(nonce, ciphertext, aad)
        value = json.loads(plaintext.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("Encrypted question content is not a record.")
        return value

    def rewrap_metadata(self, metadata: dict, new_key_version: int) -> dict:
        """Rewrap only a paper's AES data key; PDF ciphertext remains unchanged."""
        updated = self.rewrap_envelope_metadata(metadata, new_key_version)
        wrapped_hash = updated["wrapped_key_sha256"]
        digest = self._signed_metadata_digest(
            updated["paper_id"], updated.get("pdf_sha256_hash"), updated.get("pdf_keccak256_hash"),
            updated["sha256_hash"], wrapped_hash, new_key_version,
        )
        updated["signed_payload_hash"] = digest
        updated["ecdsa_signature"] = base64.b64encode(self.provider.sign_digest(bytes.fromhex(digest))).decode("ascii")
        return updated

    def rewrap_envelope_metadata(self, metadata: dict, new_key_version: int) -> dict:
        """Rewrap any AES envelope metadata without changing its ciphertext or nonce."""
        if not isinstance(metadata, dict) or not metadata.get("encrypted_aes_key"):
            raise ValueError("Encrypted envelope metadata is missing its wrapped data key.")
        old_version = int(metadata.get("key_version", 1))
        new_key_version = int(new_key_version)
        if old_version == new_key_version:
            return dict(metadata)
        wrapped = base64.b64decode(metadata["encrypted_aes_key"], validate=True)
        new_wrapped = self.provider.rewrap_data_key(wrapped, old_version, new_key_version)
        updated = dict(metadata)
        updated["encrypted_aes_key"] = base64.b64encode(new_wrapped).decode("ascii")
        updated["key_version"] = new_key_version
        updated["key_wrap_algorithm"] = self.provider.key_wrap_algorithm
        updated["wrapped_key_sha256"] = hashlib.sha256(new_wrapped).hexdigest()
        return updated

    def recover_paper(self, encrypted_bytes: bytes, metadata: dict, *, principal: dict, authorizer, audit):
        """Restore an authorized paper without returning its plaintext DEK to an API."""
        if not callable(authorizer) or not authorizer(principal, metadata.get("paper_id")):
            raise PermissionError("Key recovery is not authorized.")
        plaintext = self.decrypt_pdf(encrypted_bytes, metadata)
        audit.record({"event": "PAPER_KEY_RECOVERY_SUCCEEDED", "actor": principal.get("sub"),
                      "paper_id": metadata.get("paper_id"), "key_version": int(metadata.get("key_version", 1))})
        return plaintext


class DevelopmentKeyProvider:
    """Local development provider with encrypted private-key files; never for production."""
    key_wrap_algorithm = "RSA-4096-OAEP-SHA256-DEV"
    signature_algorithm = "ECDSA-P256-SHA256-DEV"

    def __init__(self, key_dir: str, master_secret: bytes, legacy_key_dirs=None,
                 allow_legacy_migration=False):
        self.key_dir = Path(key_dir)
        self.master_secret = master_secret
        self.legacy_key_dirs = [Path(path) for path in (legacy_key_dirs or []) if Path(path) != Path(key_dir)]
        # Plaintext import is an explicit operator action. Normal application
        # startup may verify an already-encrypted copy against a retained PEM,
        # but it must never create or remove keys implicitly.
        self.allow_legacy_migration = bool(allow_legacy_migration)
        if len(master_secret) < 16:
            raise ValueError("Development key secret must contain at least 16 bytes.")
        self.ecdsa_private_path = self.key_dir / "ecdsa_private.enc"
        self.ecdsa_public_path = self.key_dir / "ecdsa_public.pem"
        self.rsa_private_path = self.key_dir / "rsa_private.enc"
        self.rsa_public_path = self.key_dir / "rsa_public.pem"
        self.manifest_path = self.key_dir / "keyring.json"
        self._active_rsa_version = 1
        self._rsa_versions = {1: (self.rsa_private_path, self.rsa_public_path)}

    @property
    def active_wrapping_key_version(self):
        return self._active_rsa_version

    @staticmethod
    def _validate_owner_and_permissions(path, *, directory=False, repair_permissions=False):
        if path.is_symlink():
            raise RuntimeError("Key path must not be a symbolic link.")
        info = path.stat()
        if directory and not stat.S_ISDIR(info.st_mode):
            raise RuntimeError("Key directory path is not a directory.")
        if not directory and not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Key file path is not a regular file.")
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise RuntimeError("Key path is not owned by the current service user.")
        expected = 0o700 if directory else 0o600
        actual = stat.S_IMODE(info.st_mode)
        if actual & ~expected:
            if not repair_permissions:
                raise RuntimeError("Key path permissions are too broad.")
            path.chmod(expected)
            if stat.S_IMODE(path.stat().st_mode) != expected:
                raise RuntimeError("Could not restrict key path permissions.")

    def _ensure_secure_directory(self):
        self.key_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._validate_owner_and_permissions(self.key_dir, directory=True, repair_permissions=True)

    def _key(self, purpose):
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"suraksh-development-key-v1", info=purpose).derive(self.master_secret)

    def _store_private(self, path, plaintext, purpose):
        nonce = __import__("secrets").token_bytes(12)
        payload = b"SDK1" + nonce + AESGCM(self._key(purpose)).encrypt(nonce, plaintext, purpose)
        self._atomic_write(path, payload, 0o600)

    @staticmethod
    def _atomic_write(path, payload, mode):
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        try:
            os.fchmod(fd, mode)
            with os.fdopen(fd, "wb") as output:
                output.write(payload)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary_name, path)
            path.chmod(mode)
            DevelopmentKeyProvider._validate_owner_and_permissions(path, repair_permissions=False)
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            Path(temporary_name).unlink(missing_ok=True)
            raise

    def _read_private(self, path, legacy_name, purpose):
        if path.exists():
            self._validate_owner_and_permissions(path, repair_permissions=True)
            payload = path.read_bytes()
            if not payload.startswith(b"SDK1"):
                raise RuntimeError("Invalid encrypted development key file.")
            return AESGCM(self._key(purpose)).decrypt(payload[4:16], payload[16:], purpose)
        if (self.key_dir / legacy_name).exists():
            raise RuntimeError("Unprotected legacy private key detected; secure migration is required before use.")
        raise RuntimeError("Development private key is unavailable.")

    def ensure_keys(self):
        entries = (
            (self.ecdsa_private_path, self.ecdsa_public_path, "ecdsa_private.pem", b"ecdsa", lambda: ec.generate_private_key(ec.SECP256R1()), lambda key: key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)),
            (self.rsa_private_path, self.rsa_public_path, "rsa_private.pem", b"rsa", lambda: rsa.generate_private_key(public_exponent=65537, key_size=4096), lambda key: key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)),
        )
        self._ensure_secure_directory()
        for private_path, public_path, legacy_name, purpose, generate, public_bytes in entries:
            legacy_paths = [self.key_dir / legacy_name, *(directory / legacy_name for directory in self.legacy_key_dirs)]
            legacy_paths = [path for path in legacy_paths if path.exists()]
            if legacy_paths:
                # Migrate only after validating the public/private identity and
                # verifying the newly encrypted copy. Keep legacy bytes intact
                # if any step fails.
                for legacy_path in legacy_paths:
                    self._validate_owner_and_permissions(legacy_path, repair_permissions=True)
                legacy_bytes = legacy_paths[0].read_bytes()
                legacy_key = serialization.load_pem_private_key(legacy_bytes, password=None)
                legacy_public_der = legacy_key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
                for legacy_path in legacy_paths:
                    candidate_key = serialization.load_pem_private_key(legacy_path.read_bytes(), password=None)
                    candidate_public_der = candidate_key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
                    if candidate_public_der != legacy_public_der:
                        raise RuntimeError("Conflicting legacy private keys were found; migration was refused.")
                    sibling_public = legacy_path.with_name(legacy_name.replace("private.pem", "public.pem"))
                    if sibling_public.exists():
                        self._validate_owner_and_permissions(sibling_public, repair_permissions=True)
                        sibling_key = serialization.load_pem_public_key(sibling_public.read_bytes())
                        if sibling_key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != candidate_public_der:
                            raise RuntimeError("Legacy private key does not match its adjacent public key.")
                if public_path.exists():
                    stored_public = serialization.load_pem_public_key(public_path.read_bytes()).public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
                    if legacy_public_der != stored_public:
                        raise RuntimeError("Legacy private key does not match its public key.")
                if not self.allow_legacy_migration and not private_path.exists():
                    raise RuntimeError("Unprotected legacy private key detected; run the explicit development migration command.")
                created_encrypted_copy = False
                if private_path.exists():
                    encrypted_key = serialization.load_pem_private_key(
                        self._read_private(private_path, legacy_name, purpose), password=None
                    )
                else:
                    self._store_private(private_path, legacy_bytes, purpose)
                    created_encrypted_copy = True
                    encrypted_key = serialization.load_pem_private_key(self._read_private(private_path, legacy_name, purpose), password=None)
                if encrypted_key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo) != legacy_key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo):
                    if created_encrypted_copy:
                        private_path.unlink(missing_ok=True)
                    raise RuntimeError("Encrypted legacy key verification failed.")
                if not public_path.exists():
                    self._atomic_write(public_path, public_bytes(legacy_key), 0o600)
            if not private_path.exists() and public_path.exists():
                raise RuntimeError("Public key exists without its encrypted private key.")
            if not private_path.exists():
                key = generate()
                private_bytes = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                self._store_private(private_path, private_bytes, purpose)
                self._atomic_write(public_path, public_bytes(key), 0o600)
        # Plaintext source files are deliberately retained. Their retirement is
        # a separate operator action after paper dependency and backup checks.
        self._load_manifest_or_initialize()

    def _manifest(self):
        body = {"format": 1, "active_rsa_version": self._active_rsa_version,
                "rsa_versions": sorted(self._rsa_versions)}
        serialized = json.dumps(body, sort_keys=True, separators=(",", ":")).encode()
        body["mac"] = hmac.new(self._key(b"keyring-manifest"), serialized, hashlib.sha256).hexdigest()
        return body

    def _load_manifest_or_initialize(self):
        if not self.manifest_path.exists():
            self._atomic_write(self.manifest_path, json.dumps(self._manifest(), sort_keys=True).encode(), 0o600)
            return
        self._validate_owner_and_permissions(self.manifest_path, repair_permissions=True)
        try:
            content = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            supplied_mac = content.pop("mac")
            expected_mac = hmac.new(
                self._key(b"keyring-manifest"),
                json.dumps(content, sort_keys=True, separators=(",", ":")).encode(),
                hashlib.sha256,
            ).hexdigest()
            if not isinstance(supplied_mac, str) or not hmac.compare_digest(supplied_mac, expected_mac):
                raise ValueError
            versions = {int(v) for v in content["rsa_versions"]}
            active = int(content["active_rsa_version"])
            if content.get("format") != 1 or not versions or active not in versions or min(versions) < 1:
                raise ValueError
            paths = {}
            for version in versions:
                private_path, public_path = self._rsa_paths(version)
                if not private_path.exists() or not public_path.exists():
                    raise ValueError
                self._validate_owner_and_permissions(private_path, repair_permissions=True)
                self._validate_owner_and_permissions(public_path, repair_permissions=True)
                paths[version] = (private_path, public_path)
            self._rsa_versions, self._active_rsa_version = paths, active
        except (ValueError, TypeError, KeyError, OSError) as exc:
            raise RuntimeError("Development keyring manifest is invalid or references missing keys.") from exc

    def _rsa_paths(self, version):
        if version == 1:
            return self.rsa_private_path, self.rsa_public_path
        return self.key_dir / f"rsa_private_v{version}.enc", self.key_dir / f"rsa_public_v{version}.pem"

    def _write_manifest(self):
        self._atomic_write(self.manifest_path, json.dumps(self._manifest(), sort_keys=True).encode(), 0o600)

    def rotate_wrapping_key(self):
        """Create and verify a new version before atomically making it active."""
        version = max(self._rsa_versions) + 1
        private_path, public_path = self._rsa_paths(version)
        key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
        private_bytes = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        public_bytes = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        self._store_private(private_path, private_bytes, f"rsa:{version}".encode())
        self._atomic_write(public_path, public_bytes, 0o600)
        self._rsa_versions[version] = (private_path, public_path)
        test_key = AESGCM.generate_key(bit_length=256)
        wrapped = self.wrap_data_key(test_key, key_version=version)
        if self.unwrap_data_key(wrapped, key_version=version) != test_key:
            self._rsa_versions.pop(version)
            private_path.unlink(missing_ok=True)
            public_path.unlink(missing_ok=True)
            raise RuntimeError("New wrapping key failed its verification check.")
        previous_active = self._active_rsa_version
        self._active_rsa_version = version
        try:
            self._write_manifest()
        except Exception:
            self._active_rsa_version = previous_active
            self._rsa_versions.pop(version, None)
            private_path.unlink(missing_ok=True)
            public_path.unlink(missing_ok=True)
            raise
        return version

    def _load_private(self, path, legacy, purpose):
        return serialization.load_pem_private_key(self._read_private(path, legacy, purpose), password=None)

    def load_ecdsa_private(self): return self._load_private(self.ecdsa_private_path, "ecdsa_private.pem", b"ecdsa")
    def load_rsa_private(self, key_version=None):
        version = self._active_rsa_version if key_version is None else int(key_version)
        path, _ = self._rsa_versions.get(version, (None, None))
        if path is None:
            raise RuntimeError("Requested wrapping-key version is unavailable.")
        purpose = b"rsa" if version == 1 else f"rsa:{version}".encode()
        return self._load_private(path, "rsa_private.pem", purpose)
    def load_ecdsa_public(self):
        self._validate_owner_and_permissions(self.ecdsa_public_path, repair_permissions=True)
        return serialization.load_pem_public_key(self.ecdsa_public_path.read_bytes())
    def load_rsa_public(self, key_version=None):
        version = self._active_rsa_version if key_version is None else int(key_version)
        _, path = self._rsa_versions.get(version, (None, None))
        if path is None:
            raise RuntimeError("Requested wrapping-key version is unavailable.")
        self._validate_owner_and_permissions(path, repair_permissions=True)
        return serialization.load_pem_public_key(path.read_bytes())
    def sign_digest(self, digest): return self.load_ecdsa_private().sign(digest, ec.ECDSA(hashes.SHA256()))
    def verify_digest(self, signature, digest): return self.load_ecdsa_public().verify(signature, digest, ec.ECDSA(hashes.SHA256()))
    def wrap_data_key(self, key, key_version=None): return self.load_rsa_public(key_version).encrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    def unwrap_data_key(self, key, key_version=None): return self.load_rsa_private(key_version).decrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    def rewrap_data_key(self, wrapped_key, old_version, new_version):
        plaintext_data_key = self.unwrap_data_key(wrapped_key, key_version=old_version)
        return self.wrap_data_key(plaintext_data_key, key_version=new_version)


class KmsKeyProvider:
    """KMS/HSM adapter boundary. No cloud integration is enabled without an adapter."""
    key_wrap_algorithm = "KMS-ENVELOPE"
    signature_algorithm = "KMS-ECDSA-P256-SHA256"

    def __init__(self, adapter=None): self.adapter = adapter
    def _require(self):
        if self.adapter is None:
            raise RuntimeError("No KMS/HSM adapter is configured; secure paper operations are disabled.")
        return self.adapter
    def ensure_keys(self):
        adapter = self._require()
        adapter.ensure_keys()
    @property
    def active_wrapping_key_version(self): return self._require().active_wrapping_key_version
    def sign_digest(self, digest): return self._require().sign_digest(digest)
    def verify_digest(self, signature, digest): return self._require().verify_digest(signature, digest)
    def wrap_data_key(self, key, key_version=None): return self._require().encrypt_data_key(key, key_version=key_version)
    def unwrap_data_key(self, key, key_version=None): return self._require().decrypt_data_key(key, key_version=key_version)
    def rewrap_data_key(self, wrapped_key, old_version, new_version):
        return self._require().rewrap_data_key(wrapped_key, old_version, new_version)
    def rotate_wrapping_key(self): return self._require().rotate_wrapping_key()
    def load_ecdsa_private(self): raise RuntimeError("KMS signing keys are non-exportable.")
    def load_ecdsa_public(self): return self._require().load_ecdsa_public()
    def load_rsa_private(self): raise RuntimeError("KMS unwrap keys are non-exportable.")
    def load_rsa_public(self): return self._require().load_rsa_public()


def create_key_provider(app_env: str, provider_name: str | None, development_secret: bytes | None,
                       key_dir: str, kms_adapter=None, legacy_key_dirs=None):
    """Select a key provider without ever falling back from production to local files."""
    if app_env not in {"development", "production"}:
        raise RuntimeError("APP_ENV must be development or production.")
    selected = provider_name or ("development" if app_env == "development" else "kms")
    if app_env == "production" and selected != "kms":
        raise RuntimeError("Production requires the KMS/HSM provider; local development keys are forbidden.")
    if selected == "development":
        if app_env != "development":
            raise RuntimeError("Production requires the KMS/HSM provider; local development keys are forbidden.")
        if not development_secret:
            raise RuntimeError("DEVELOPMENT_KEY_SECRET is required for encrypted local development keys.")
        return DevelopmentKeyProvider(key_dir, development_secret, legacy_key_dirs=legacy_key_dirs)
    if selected == "kms":
        provider = KmsKeyProvider(kms_adapter)
        if app_env == "production":
            provider._require()
        return provider
    raise RuntimeError("Unsupported key provider selection.")
