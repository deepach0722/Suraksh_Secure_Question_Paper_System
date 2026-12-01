"""Dry-run or explicitly import verified legacy PEM keys into the dev keyring.

This utility only touches local files. It never connects to a database or
external service, and it never removes plaintext source files.
"""
import argparse
import os
import stat
from pathlib import Path

from cryptography.hazmat.primitives import serialization

from .config import BASE_DIR, settings
from .services.security import DevelopmentKeyProvider


KEYS = ("ecdsa", "rsa")


def inspect_source(source: Path):
    """Validate type, owner and key pair identities without printing key data."""
    if source.is_symlink() or not source.is_dir():
        raise ValueError("Source must be a regular, non-symlink directory.")
    directory_stat = source.stat()
    if hasattr(os, "getuid") and directory_stat.st_uid != os.getuid():
        raise ValueError("Source directory is not owned by the current service user.")
    for name in KEYS:
        private_path = source / f"{name}_private.pem"
        public_path = source / f"{name}_public.pem"
        for path in (private_path, public_path):
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected regular {name} key files; symlinks are refused.")
            info = path.stat()
            if hasattr(os, "getuid") and info.st_uid != os.getuid():
                raise ValueError(f"{name} key file is not owned by the current service user.")
        private_key = serialization.load_pem_private_key(private_path.read_bytes(), password=None)
        public_key = serialization.load_pem_public_key(public_path.read_bytes())
        private_der = private_key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        public_der = public_key.public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        if private_der != public_der:
            raise ValueError(f"{name} private/public key mismatch; refusing migration.")
        if name == "rsa" and (not hasattr(private_key, "key_size") or private_key.key_size < 3072):
            raise ValueError("RSA key is below the accepted 3072-bit minimum.")
        if name == "ecdsa" and getattr(getattr(private_key, "curve", None), "name", None) != "secp256r1":
            raise ValueError("ECDSA key is not on P-256.")
    return True


def main():
    parser = argparse.ArgumentParser(description="Safely inspect or import legacy keys into local development key storage.")
    parser.add_argument("--source-dir", required=True, help="directory containing matching legacy PEM key pairs")
    parser.add_argument("--apply", action="store_true", help="create/verify encrypted keyring copies; originals remain")
    parser.add_argument("--confirm-provenance", action="store_true",
                        help="attest these keys are development-only and not required by production papers")
    args = parser.parse_args()
    if settings.app_env != "development":
        parser.error("Legacy key migration is development-only.")
    if not settings.development_key_secret:
        parser.error("DEVELOPMENT_KEY_SECRET is required.")
    if args.apply and not args.confirm_provenance:
        parser.error("--apply requires --confirm-provenance after independently verifying key provenance.")

    requested_source = Path(args.source_dir).expanduser()
    if requested_source.is_symlink():
        parser.error("Source directory must not be a symbolic link.")
    source = requested_source.resolve(strict=True)
    backend_root = BASE_DIR.resolve()
    if source == backend_root or backend_root not in source.parents or source.name != "keys":
        parser.error("Source must be an existing keys directory inside this backend project.")
    try:
        inspect_source(source)
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))

    target = (Path(settings.storage_dir) / "keys").resolve()
    if not args.apply:
        print("Dry run passed: 2 private/public pairs are structurally valid and match.")
        print("No files were changed. Provenance and paper dependencies still require independent verification.")
        return 0

    provider = DevelopmentKeyProvider(
        str(target), settings.development_key_secret.encode("utf-8"),
        legacy_key_dirs=[str(source)], allow_legacy_migration=True,
    )
    provider.ensure_keys()
    # Validate actual encrypted private keys with working wrap/unwrap and
    # sign/verify operations before reporting completion.
    sample_data_key = bytes(range(32))
    if provider.unwrap_data_key(provider.wrap_data_key(sample_data_key)) != sample_data_key:
        raise RuntimeError("RSA encrypted-key verification failed.")
    signature = provider.sign_digest(b"legacy-key-migration-check")
    provider.verify_digest(signature, b"legacy-key-migration-check")
    print("Encrypted development keyring copies verified; plaintext originals were retained.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
