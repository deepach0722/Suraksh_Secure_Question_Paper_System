"""Explainable adaptive login-risk policy; inputs must be trusted observations.

Scoring policy (maximum 100): recent failed authentication attempts add 12 each
(capped at five); an IP change adds 25; repeated activity from an IP adds 5 per
attempt above seven (capped at 25); and an explicitly trusted location change
adds 25. LOW is <25, MEDIUM is 25-59, HIGH is 60-79, CRITICAL is >=80.
An IP change or trusted location change alone can require another face match,
but can never lock an account. HIGH locks for 15 minutes; CRITICAL for 30.
"""


def assess_login_risk(
    failed_attempts: int,
    ip_changed: bool,
    ip_attempts: int,
    trusted_location_changed: bool | None = None,
) -> dict:
    failed_attempts = max(0, int(failed_attempts))
    ip_attempts = max(0, int(ip_attempts))
    score = min(failed_attempts, 5) * 12
    reasons = []
    if failed_attempts:
        reasons.append("recent_failed_logins")
    if ip_changed:
        score += 25
        reasons.append("new_ip_address")
    if ip_attempts >= 8:
        score += min(25, (ip_attempts - 7) * 5)
        reasons.append("high_ip_attempt_volume")
    if trusted_location_changed is True:
        score += 25
        reasons.append("trusted_location_changed")

    score = min(score, 100)
    level = "low" if score < 25 else "medium" if score < 60 else "high" if score < 80 else "critical"
    policy = {
        "low": ("allow_to_face_verification", 1, 0),
        "medium": ("require_additional_face_verification", 2, 0),
        "high": ("deny_and_temporarily_lock", 0, 15),
        "critical": ("deny_and_temporarily_lock", 0, 30),
    }
    action, face_matches, lockout_minutes = policy[level]
    return {
        "score": score,
        "level": level,
        "action": action,
        "required_face_matches": face_matches,
        "lockout_minutes": lockout_minutes,
        "reasons": reasons,
    }


def required_face_matches(risk_level: str) -> int:
    return {"low": 1, "medium": 2, "high": 0, "critical": 0}.get(risk_level, 0)
