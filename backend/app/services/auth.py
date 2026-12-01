import bcrypt
import jwt
from datetime import datetime, timedelta, timezone

from ..config import settings


def hash_password(password: str) -> str:
    password_bytes = password.encode("utf-8")
    hashed = bcrypt.hashpw(password_bytes, bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    return bcrypt.checkpw(
        password.encode("utf-8"),
        password_hash.encode("utf-8"),
    )


def create_access_token(
    user_id: int,
    username: str,
    role: str,
    center_id=None,
    token_use: str = "access",
    expires_minutes: int | None = None,
    jti: str | None = None,
    auth_ip_hash: str | None = None,
    actor_hash: str | None = None,
    risk_level: str | None = None,
    trusted_location_hash: str | None = None,
) -> str:
    payload = {
        "sub": str(user_id),
        "username": username,
        "role": role,
        "center_id": center_id,
        "token_use": token_use,
        "exp": datetime.now(timezone.utc)
        + timedelta(minutes=expires_minutes or settings.jwt_expire_minutes),
    }
    if jti:
        payload["jti"] = jti
    if auth_ip_hash:
        payload["auth_ip_hash"] = auth_ip_hash
    if actor_hash:
        payload["actor_hash"] = actor_hash
    if risk_level:
        payload["risk_level"] = risk_level
    if trusted_location_hash:
        payload["trusted_location_hash"] = trusted_location_hash

    return jwt.encode(
        payload,
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


def decode_access_token(token: str) -> dict:
    return jwt.decode(
        token,
        settings.jwt_secret,
        algorithms=[settings.jwt_algorithm],
    )
