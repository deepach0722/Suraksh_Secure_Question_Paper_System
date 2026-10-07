import httpx

from ..config import settings


class SecureObjectStorage:
    """Supabase Storage for encrypted question papers."""

    def __init__(self):
        
        
        self.bucket = settings.supabase_bucket
        self.base_url = f"{settings.supabase_url}/storage/v1/object"

        self.headers = {
            "Authorization": f"Bearer {settings.supabase_key}",
            "apikey": settings.supabase_key,
        }

    @property
    def mode(self):
        return "supabase-storage"

    def put(
        self,
        object_name: str,
        data: bytes,
        content_type: str = "application/octet-stream",
    ):
        url = f"{self.base_url}/{self.bucket}/{object_name}"

        response = httpx.post(
            url,
            headers={
                **self.headers,
                "Content-Type": content_type,
                "x-upsert": "true",
            },
            content=data,
            timeout=30.0,
        )

        response.raise_for_status()

        return f"supabase://{self.bucket}/{object_name}"

    def get(self, object_name: str) -> bytes:
        url = f"{self.base_url}/{self.bucket}/{object_name}"

        response = httpx.get(
            url,
            headers=self.headers,
            timeout=30.0,
        )

        response.raise_for_status()

        return response.content

    def delete(self, object_name: str):
        url = f"{self.base_url}/{self.bucket}"

        response = httpx.request(
            "DELETE",
            url,
            headers={
                **self.headers,
                "Content-Type": "application/json",
            },
            json={"prefixes": [object_name]},
            timeout=30.0,
        )

        response.raise_for_status()