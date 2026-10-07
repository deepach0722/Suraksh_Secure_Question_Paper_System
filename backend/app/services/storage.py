from pathlib import Path
from typing import Optional

from ..config import settings

try:
    from minio import Minio
    from minio.error import S3Error
except ImportError:  # pragma: no cover
    Minio = None
    S3Error = Exception


class SecureObjectStorage:
    """MinIO storage with a local fallback for development/testing."""

    def __init__(self):
        self.local_dir = Path(settings.storage_dir) / "secure_objects"
        self.local_dir.mkdir(parents=True, exist_ok=True)
        self.client = None
        self.bucket = settings.minio_bucket
        if Minio is not None:
            try:
                client = Minio(
                    settings.minio_endpoint,
                    access_key=settings.minio_access_key,
                    secret_key=settings.minio_secret_key,
                    secure=settings.minio_secure,
                )
                if not client.bucket_exists(self.bucket):
                    client.make_bucket(self.bucket)
                self.client = client
            except Exception:
                self.client = None

    @property
    def mode(self):
        return "minio" if self.client else "local"

    def put(self, object_name: str, data: bytes, content_type: str = "application/octet-stream"):
        if self.client:
            from io import BytesIO
            self.client.put_object(
                self.bucket,
                object_name,
                BytesIO(data),
                length=len(data),
                content_type=content_type,
            )
            return f"minio://{self.bucket}/{object_name}"
        path = self.local_dir / object_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return str(path)

    def get(self, object_name: str) -> bytes:
        if self.client:
            response = self.client.get_object(self.bucket, object_name)
            try:
                return response.read()
            finally:
                response.close()
                response.release_conn()
        return (self.local_dir / object_name).read_bytes()

    def delete(self, object_name: str):
        if self.client:
            self.client.remove_object(self.bucket, object_name)
        else:
            (self.local_dir / object_name).unlink(missing_ok=True)
