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
import json
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class SecurityManager:
    def __init__(self, key_dir: str):
        self.key_dir = Path(key_dir)
        self.key_dir.mkdir(parents=True, exist_ok=True)
        self.ecdsa_private_path = self.key_dir / "ecdsa_private.pem"
        self.ecdsa_public_path = self.key_dir / "ecdsa_public.pem"
        self.rsa_private_path = self.key_dir / "rsa_private.pem"
        self.rsa_public_path = self.key_dir / "rsa_public.pem"
        self._ensure_keys()

    def _ensure_keys(self):
        if not self.ecdsa_private_path.exists():
            private_key = ec.generate_private_key(ec.SECP256R1())
            self.ecdsa_private_path.write_bytes(
                private_key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            self.ecdsa_public_path.write_bytes(
                private_key.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )

        if not self.rsa_private_path.exists():
            private_key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
            self.rsa_private_path.write_bytes(
                private_key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
            self.rsa_public_path.write_bytes(
                private_key.public_key().public_bytes(
                    serialization.Encoding.PEM,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
            )

    def _load_ecdsa_private(self):
        return serialization.load_pem_private_key(self.ecdsa_private_path.read_bytes(), password=None)

    def _load_ecdsa_public(self):
        return serialization.load_pem_public_key(self.ecdsa_public_path.read_bytes())

    def _load_rsa_private(self):
        return serialization.load_pem_private_key(self.rsa_private_path.read_bytes(), password=None)

    def _load_rsa_public(self):
        return serialization.load_pem_public_key(self.rsa_public_path.read_bytes())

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

        sha256_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        signature = self._load_ecdsa_private().sign(
            bytes.fromhex(sha256_hash), ec.ECDSA(hashes.SHA256())
        )

        wrapped_key = self._load_rsa_public().encrypt(
            aes_key,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )

        secure_metadata = {
            **metadata,
            "paper_id": paper_id,
            "encryption_algorithm": "AES-256-GCM",
            "key_wrap_algorithm": "RSA-4096-OAEP-SHA256",
            "hash_algorithm": "SHA-256",
            "signature_algorithm": "ECDSA-P256-SHA256",
            "sha256_hash": sha256_hash,
            "ecdsa_signature": base64.b64encode(signature).decode(),
            "encrypted_aes_key": base64.b64encode(wrapped_key).decode(),
            "nonce": base64.b64encode(nonce).decode(),
        }
        return encrypted_bytes, secure_metadata

    def verify_package(self, encrypted_bytes: bytes, metadata: dict):
        actual_hash = hashlib.sha256(encrypted_bytes).hexdigest()
        if actual_hash != metadata.get("sha256_hash"):
            return {"valid": False, "reason": "SHA-256 hash mismatch."}
        try:
            self._load_ecdsa_public().verify(
                base64.b64decode(metadata["ecdsa_signature"]),
                bytes.fromhex(actual_hash),
                ec.ECDSA(hashes.SHA256()),
            )
        except Exception:
            return {"valid": False, "reason": "ECDSA signature verification failed."}
        return {"valid": True, "reason": "Hash and ECDSA signature verified."}

    def decrypt_pdf(self, encrypted_bytes: bytes, metadata: dict) -> bytes:
        verification = self.verify_package(encrypted_bytes, metadata)
        if not verification["valid"]:
            raise ValueError(verification["reason"])

        package = json.loads(encrypted_bytes.decode())
        wrapped_key = base64.b64decode(metadata["encrypted_aes_key"])
        aes_key = self._load_rsa_private().decrypt(
            wrapped_key,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
        nonce = base64.b64decode(package["nonce"])
        ciphertext = base64.b64decode(package["ciphertext"])
        return AESGCM(aes_key).decrypt(nonce, ciphertext, metadata["paper_id"].encode())
