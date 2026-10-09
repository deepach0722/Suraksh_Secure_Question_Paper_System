from pathlib import Path
from uuid import uuid4
import json
import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from typing import Literal
from fastapi import File, Form, UploadFile
from fastapi import FastAPI, HTTPException, Header, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
import psycopg
from .services.face_service import (
    encode_face,
    compare_faces,
    check_liveness,
)
from fastapi import Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from .services.auth import (
    verify_password,
    create_access_token,
    decode_access_token,
    hash_password,
)
from fastapi.responses import Response
from .config import settings
from .services.audit import AuditService
from .services.extractor import extract_questions
from .services.formatter import parse_question
from .services.metadata import MetadataStore
from .services.pdf_generator import generate_pdf
from .services.security import SecurityManager
from .services.selector import select_questions
from .services.storage import SecureObjectStorage
from .services.schema import ensure_center_schema


ROOT = Path(settings.storage_dir)
ROOT.mkdir(parents=True, exist_ok=True)

(ROOT / "keys").mkdir(parents=True, exist_ok=True)


app = FastAPI(
    title="Suraksh Secure Question Paper System",
    version="4.0.0"
)
security_scheme = HTTPBearer()


security_scheme = HTTPBearer()


def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_scheme)
):
    try:
        return decode_access_token(credentials.credentials)
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token"
        )


def require_role(required_role: str):
    def role_checker(current_user=Depends(get_current_user)):
        if current_user["role"] != required_role:
            raise HTTPException(
                status_code=403,
                detail="Access denied"
            )
        return current_user

    return role_checker


def require_master_admin(current_user=Depends(get_current_user)):
    if current_user.get("role") not in {"CONTROLLER", "MASTER_CENTER"}:
        raise HTTPException(status_code=403, detail="Master Center access required.")
    if current_user.get("role") == "MASTER_CENTER" and not current_user.get("center_id"):
        raise HTTPException(status_code=403, detail="Master account is not linked to a center.")
    return current_user


def managed_center_ids(conn, current_user):
    if current_user.get("role") == "CONTROLLER":
        rows = conn.execute("SELECT id FROM exam_centers").fetchall()
    else:
        center_id = current_user.get("center_id")
        if not center_id:
            raise HTTPException(status_code=403, detail="Master account is not linked to a center.")
        rows = conn.execute(
            """
            WITH RECURSIVE center_tree(id) AS (
                SELECT id FROM exam_centers WHERE id = %s
                UNION
                SELECT child.id
                FROM exam_centers child
                JOIN center_tree parent ON child.parent_center_id = parent.id
            )
            SELECT id FROM center_tree
            """,
            (center_id,),
        ).fetchall()
    return {row[0] for row in rows}


def ensure_master_resource_access(resource, current_user):
    if current_user.get("role") != "MASTER_CENTER":
        return
    owner_center_id = resource.get("owner_center_id")
    if owner_center_id is None and isinstance(resource.get("metadata"), dict):
        owner_center_id = resource["metadata"].get("owner_center_id")
    if str(owner_center_id) != str(current_user.get("center_id")):
        raise HTTPException(status_code=403, detail="This resource belongs to another center.")


allowed_origins = [
    origin.strip()
    for origin in settings.cors_origins.split(",")
    if origin.strip()
]
local_frontend_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
if set(allowed_origins).intersection(local_frontend_origins):
    allowed_origins = list(dict.fromkeys(allowed_origins + local_frontend_origins))

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


question_banks = {}
generated_papers = {}

security = SecurityManager(str(ROOT / "keys"))
object_storage = SecureObjectStorage()
metadata_store = MetadataStore()
audit = AuditService()


class GenerateRequest(BaseModel):
    bank_id: str
    number_of_questions: int
    exam_name: str = "Question Paper"


class SecureRequest(BaseModel):
    release_at: datetime | None = None


class PaperAssignmentRequest(BaseModel):
    paper_id: str
    center_id: int | None = None
    center_ids: list[int] | None = None
    release_at: datetime


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "storage": object_storage.mode,
        "metadata": metadata_store.mode,
        "audit": (
            "hyperledger-fabric"
            if settings.fabric_audit_url
            else "local-audit-fallback"
        ),
    }

@app.get("/api/auth/me")
def get_me(current_user=Depends(get_current_user)):
    return {
        "user": current_user
    }
@app.post("/api/question-bank/upload")
async def upload_question_bank(
    file: UploadFile = File(...),
    current_user=Depends(require_master_admin)
):
    if not file.filename:
        raise HTTPException(400, "No file selected.")

    ext = Path(file.filename).suffix.lower()

    if ext not in [".pptx", ".pdf"]:
        raise HTTPException(
            400,
            "Only PPTX and PDF files are supported."
        )

    bank_id = uuid4().hex
    file_path = ROOT / f"{bank_id}{ext}"

    file_path.write_bytes(await file.read())

    try:
        raw, questions = extract_questions(str(file_path))

    except Exception as e:
        file_path.unlink(missing_ok=True)
        raise HTTPException(
            400,
            f"Could not process file: {e}"
        )

    if not questions:
        file_path.unlink(missing_ok=True)
        raise HTTPException(
            400,
            "No numbered questions were detected. "
            "Use formats such as 1., 2., 3. ..."
        )

    question_banks[bank_id] = {
        "filename": file.filename,
        "path": str(file_path),
        "raw_text": raw,
        "questions": questions,
        "owner_center_id": current_user.get("center_id"),
    }

    return {
        "bank_id": bank_id,
        "filename": file.filename,
        "question_count": len(questions),
        "questions": questions,
    }


@app.get("/api/question-bank/{bank_id}/questions")
def get_questions(
    bank_id: str,
    current_user=Depends(require_master_admin)
):
    bank = question_banks.get(bank_id)

    if not bank:
        raise HTTPException(
            404,
            "Question bank not found."
        )

    ensure_master_resource_access(bank, current_user)

    return {
        "count": len(bank["questions"]),
        "questions": bank["questions"],
    }
class LoginRequest(BaseModel):
    username: str
    password: str


@app.post("/api/auth/login")
def login(data: LoginRequest):
    with psycopg.connect(settings.postgres_dsn) as conn:
        row = conn.execute(
            """
            SELECT u.id, u.username, u.password_hash, u.role, u.center_id,
                   u.is_active, ec.name
            FROM users u
            LEFT JOIN exam_centers ec ON ec.id = u.center_id
            WHERE LOWER(u.username) = LOWER(%s)
            """,
            (data.username,),
        ).fetchone()

    if not row:
        audit.record(
            {
                "event": "LOGIN_REJECTED",
                "actor": data.username,
                "reason": "UNKNOWN_USERNAME",
            }
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password",
        )

    user_id, username, password_hash, role, center_id, is_active, center_name = row

    if not is_active:
        audit.record(
            {
                "event": "LOGIN_REJECTED",
                "actor": username,
                "center_id": center_id,
                "reason": "INACTIVE_ACCOUNT",
            }
        )
        raise HTTPException(
            status_code=403,
            detail="User account is inactive",
        )

    if not verify_password(data.password, password_hash):
        audit.record(
            {
                "event": "LOGIN_REJECTED",
                "actor": username,
                "center_id": center_id,
                "reason": "INVALID_PASSWORD",
            }
        )
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password",
        )

    audit.record(
        {
            "event": "LOGIN_CREDENTIALS_ACCEPTED",
            "actor": username,
            "role": role,
            "center_id": center_id,
        }
    )

    token = create_access_token(
        user_id=user_id,
        username=username,
        role=role,
        center_id=center_id,
    )

    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {
            "id": user_id,
            "username": username,
            "role": role,
            "center_id": center_id,
            "center_name": center_name,
        },
    }


@app.get("/api/auth/centers")
def get_registration_parent_centers():
    """Return active Master Centers for unauthenticated Sub-Center registration."""
    ensure_center_schema()
    with psycopg.connect(settings.postgres_dsn) as conn:
        rows = conn.execute(
            """
            SELECT ec.id, ec.name, ec.code
            FROM exam_centers ec
            WHERE ec.is_active = TRUE
              AND EXISTS (
                  SELECT 1 FROM users u
                  WHERE u.center_id = ec.id AND u.role = 'MASTER_CENTER' AND u.is_active = TRUE
              )
            ORDER BY ec.name
            """
        ).fetchall()
    return {
        "centers": [
            {"id": row[0], "name": row[1], "code": row[2]}
            for row in rows
        ]
    }


def _validate_center_registration_fields(name, code, username, password):
    name = name.strip()
    code = code.strip().upper()
    username = username.strip().lower()
    if not 2 <= len(name) <= 120:
        raise HTTPException(status_code=400, detail="Center name must be 2 to 120 characters.")
    if not 2 <= len(code) <= 32:
        raise HTTPException(status_code=400, detail="Center code must be 2 to 32 characters.")
    if not 3 <= len(username) <= 64:
        raise HTTPException(status_code=400, detail="Username must be 3 to 64 characters.")
    if len(password) < 8 or len(password.encode("utf-8")) > 72:
        raise HTTPException(status_code=400, detail="Password must be 8 to 72 bytes.")
    return name, code, username


async def _registration_face_embedding(files: list[UploadFile]):
    if len(files) < 3:
        raise HTTPException(status_code=400, detail="Capture your face with at least 3 camera frames.")
    frames = []
    for file in files[:5]:
        image_bytes = await file.read()
        if not image_bytes:
            raise HTTPException(status_code=400, detail="An empty camera frame was received.")
        frames.append(image_bytes)
    try:
        liveness = check_liveness(frames)
        if not liveness["live"]:
            raise HTTPException(
                status_code=400,
                detail=f"Face registration liveness check failed: {liveness['reason']}. Please move your head slightly and capture again.",
            )
        return json.dumps(encode_face(frames[-1]))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/auth/center-registration-requests")
async def request_center_registration(
    name: str = Form(...),
    code: str = Form(...),
    username: str = Form(...),
    password: str = Form(...),
    parent_center_id: int | None = Form(default=None),
    center_type: Literal["MASTER_CENTER", "SUB_CENTER"] = Form(default="SUB_CENTER"),
    files: list[UploadFile] = File(...),
):
    """Register Master Centers immediately and Sub-Centers under their selected Master."""
    ensure_center_schema()
    name, code, username = _validate_center_registration_fields(name, code, username, password)
    face_embedding = await _registration_face_embedding(files)

    if center_type == "MASTER_CENTER":
        if parent_center_id is not None:
            raise HTTPException(status_code=400, detail="A Master Center cannot have a parent center.")
        registration_status = "APPROVED"
        account_role = "MASTER_CENTER"
        is_active = True
    else:
        if parent_center_id is None:
            raise HTTPException(status_code=400, detail="Choose the Master Center for this Sub-Center.")
        registration_status = "APPROVED"
        account_role = "CENTER_OFFICER"
        is_active = True

    try:
        with psycopg.connect(settings.postgres_dsn) as conn:
            if parent_center_id is not None:
                parent = conn.execute(
                    """
                    SELECT ec.id FROM exam_centers ec
                    WHERE ec.id = %s AND ec.is_active = TRUE
                      AND EXISTS (
                          SELECT 1 FROM users u
                          WHERE u.center_id = ec.id AND u.role = 'MASTER_CENTER' AND u.is_active = TRUE
                      )
                    """,
                    (parent_center_id,),
                ).fetchone()
                if not parent:
                    raise HTTPException(status_code=404, detail="Choose an active Master Center.")

            duplicate = conn.execute(
                """
                SELECT EXISTS(SELECT 1 FROM exam_centers WHERE LOWER(code) = LOWER(%s)),
                       EXISTS(SELECT 1 FROM users WHERE LOWER(username) = LOWER(%s))
                """,
                (code, username),
            ).fetchone()
            if duplicate[0]:
                raise HTTPException(status_code=409, detail="Center code is already registered.")
            if duplicate[1]:
                raise HTTPException(status_code=409, detail="Username is already registered.")

            center = conn.execute(
                """
                INSERT INTO exam_centers
                    (name, code, parent_center_id, is_active, registration_status)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id
                """,
                (name, code, parent_center_id, is_active, registration_status),
            ).fetchone()
            center_id = center[0]
            user = conn.execute(
                """
                INSERT INTO users (username, password_hash, role, center_id, is_active, face_embedding)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (username, hash_password(password), account_role, center_id, is_active, face_embedding),
            ).fetchone()
            user_id = user[0]
            conn.commit()
    except psycopg.errors.UniqueViolation as exc:
        raise HTTPException(status_code=409, detail="Center code or username is already registered.") from exc

    audit.record(
        {
            "event": "MASTER_CENTER_REGISTERED" if center_type == "MASTER_CENTER" else "SUB_CENTER_REGISTERED",
            "actor": username,
            "center_id": center_id,
            "center_name": name,
            "center_code": code,
            "parent_center_id": parent_center_id,
            "center_type": center_type,
        }
    )
    audit.record({"event": "FACE_ENROLLED", "actor": username, "center_id": center_id, "user_id": user_id})
    return {
        "message": (
            "Master Center and face registered. You can sign in now."
            if center_type == "MASTER_CENTER"
            else "Sub-Center and face registered under its selected Master Center. You can sign in now."
        ),
        "center_id": center_id,
        "status": registration_status,
    }


@app.post("/api/exam/generate")
def generate_question_paper(
    request: GenerateRequest,
    current_user=Depends(require_master_admin)
):
    bank = question_banks.get(request.bank_id)

    if not bank:
        raise HTTPException(
            404,
            "Question bank not found."
        )

    ensure_master_resource_access(bank, current_user)

    try:
        selected_numbers = select_questions(
            bank["questions"],
            request.number_of_questions
        )

    except ValueError as e:
        raise HTTPException(400, str(e))

    selected_questions = [
        bank["questions"][n - 1]["text"]
        for n in selected_numbers
    ]

    paper_id = uuid4().hex

    generated_papers[paper_id] = {
        "exam_name": request.exam_name,
        "questions": selected_questions,
        "source_numbers": selected_numbers,
        "owner_center_id": current_user.get("center_id"),
    }

    result = {
        "paper_id": paper_id,
        "exam_name": request.exam_name,
        "question_count": len(selected_questions),
    }
    if current_user.get("role") != "MASTER_CENTER":
        result["questions"] = [
            {
                "number": i + 1,
                "source_question": n,
                "text": q,
                "formatted": parse_question(q),
            }
            for i, (n, q) in enumerate(
                zip(selected_numbers, selected_questions)
            )
        ]
    else:
        result["questions"] = []
    return result


@app.post("/api/exam/{paper_id}/generate-pdf")
def generate_question_paper_pdf(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    if current_user.get("role") == "MASTER_CENTER":
        raise HTTPException(
            status_code=403,
            detail="Master Centers cannot generate or download an unencrypted PDF.",
        )

    paper = generated_papers.get(paper_id)

    if not paper:
        raise HTTPException(
            404,
            "Generated paper not found."
        )

    ensure_master_resource_access(paper, current_user)

    pdf_path = ROOT / f"SURAKSH_{paper_id}.pdf"

    generate_pdf(
        str(pdf_path),
        paper["exam_name"],
        paper["questions"]
    )

    paper["pdf_path"] = str(pdf_path)

    return {
        "download_url": f"/api/exam/{paper_id}/download"
    }


@app.get("/api/exam/{paper_id}/download")
def download_pdf(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    if current_user.get("role") == "MASTER_CENTER":
        raise HTTPException(
            status_code=403,
            detail="Master Centers cannot download an unencrypted PDF.",
        )

    paper = generated_papers.get(paper_id)

    if not paper or "pdf_path" not in paper:
        raise HTTPException(
            404,
            "PDF has not been generated."
        )

    ensure_master_resource_access(paper, current_user)

    return FileResponse(
        paper["pdf_path"],
        media_type="application/pdf",
        filename="Suraksh_Question_Paper.pdf"
    )


@app.post("/api/exam/{paper_id}/secure")
def secure_question_paper(
    paper_id: str,
    request: SecureRequest | None = None,
    current_user=Depends(require_master_admin)
):
    """Encrypt, hash, sign, wrap AES key, store, and audit a generated PDF."""

    paper = generated_papers.get(paper_id)

    if not paper:
        raise HTTPException(
            404,
            "Generated paper not found."
        )

    ensure_master_resource_access(paper, current_user)

    is_master_center = current_user.get("role") == "MASTER_CENTER"
    if is_master_center and paper.get("secured"):
        raise HTTPException(status_code=409, detail="This paper has already been encrypted and secured.")
    release_at = request.release_at if request and not is_master_center else None
    if is_master_center and request and request.release_at is not None:
        raise HTTPException(
            status_code=400,
            detail="Choose Sub-Center(s) in the release section after securing this paper.",
        )
    if release_at is not None:
        if release_at.tzinfo is None:
            raise HTTPException(
                status_code=400,
                detail="release_at must include a timezone",
            )
        if release_at <= datetime.now(timezone.utc):
            raise HTTPException(
                status_code=400,
                detail="release_at must be in the future",
            )

    if "pdf_path" not in paper:
        pdf_path = ROOT / f"SURAKSH_{paper_id}.pdf"

        generate_pdf(
            str(pdf_path),
            paper["exam_name"],
            paper["questions"]
        )

        paper["pdf_path"] = str(pdf_path)

    try:
        plain_bytes = Path(
            paper["pdf_path"]
        ).read_bytes()

        encrypted_bytes, secure_metadata = security.secure_pdf(
            plain_bytes,
            paper_id,
            {
                "exam_name": paper["exam_name"],
                "question_count": len(paper["questions"]),
                "source_numbers": paper["source_numbers"],
            },
        )

        share_token = None if is_master_center else secrets.token_urlsafe(32)
        secure_metadata["release_at"] = (
            release_at.astimezone(timezone.utc).isoformat()
            if release_at
            else None
        )
        if share_token:
            secure_metadata["share_token_hash"] = hashlib.sha256(
                share_token.encode("utf-8")
            ).hexdigest()

        object_name = (
            f"{paper_id}/encrypted_question_paper.bin"
        )

        storage_ref = object_storage.put(
            object_name,
            encrypted_bytes
        )

        secure_metadata["storage_reference"] = storage_ref
        secure_metadata["object_name"] = object_name
        secure_metadata["owner_center_id"] = current_user.get("center_id")

        metadata_store.save(
            paper_id,
            paper["exam_name"],
            len(paper["questions"]),
            paper["source_numbers"],
            object_name,
            secure_metadata,
        )

        audit_result = audit.record(
            {
                "event": "PAPER_SECURED",
                "actor": current_user.get("username"),
                "paper_id": paper_id,
                "sha256_hash": secure_metadata["sha256_hash"],
                "storage_reference": storage_ref,
                "release_at": secure_metadata["release_at"],
            }
        )

        # Remove plaintext after successful secure storage.
        Path(paper["pdf_path"]).unlink(missing_ok=True)
        paper.pop("pdf_path", None)
        if is_master_center:
            paper["questions"] = []
            paper["source_numbers"] = []

        paper["secured"] = True

        return {
            "paper_id": paper_id,
            "status": "secured",
            "storage": object_storage.mode,
            "metadata": metadata_store.mode,
            "hash": secure_metadata["sha256_hash"],
            "signature_algorithm": secure_metadata[
                "signature_algorithm"
            ],
            "encryption_algorithm": secure_metadata[
                "encryption_algorithm"
            ],
            "storage_reference": storage_ref,
            "release_at": secure_metadata["release_at"],
            "share_token": share_token,
            "audit": audit_result,
        }

    except Exception as exc:
        raise HTTPException(
            500,
            f"Security processing failed: {exc}"
        )


def _get_shared_paper_record(paper_id: str, share_token: str | None):
    record = metadata_store.get(paper_id)
    if not record or not share_token:
        raise HTTPException(status_code=404, detail="Paper link is invalid or expired.")

    stored_hash = (record.get("metadata") or {}).get("share_token_hash")
    supplied_hash = hashlib.sha256(share_token.encode("utf-8")).hexdigest()
    if not stored_hash or not hmac.compare_digest(stored_hash, supplied_hash):
        raise HTTPException(status_code=404, detail="Paper link is invalid or expired.")

    return record


def _shared_release_at(metadata: dict) -> datetime | None:
    release_at_value = metadata.get("release_at")
    if not release_at_value:
        return None

    try:
        release_at = datetime.fromisoformat(release_at_value.replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail="Paper release schedule is invalid.") from exc

    if release_at.tzinfo is None:
        release_at = release_at.replace(tzinfo=timezone.utc)
    return release_at.astimezone(timezone.utc)


@app.get("/api/exam/{paper_id}/release-status")
def get_shared_release_status(
    paper_id: str,
    share_token: str | None = Header(default=None, alias="X-Paper-Share-Token"),
):
    record = _get_shared_paper_record(paper_id, share_token)
    release_at = _shared_release_at(record["metadata"])
    released = release_at is None or datetime.now(timezone.utc) >= release_at

    return {
        "paper_id": paper_id,
        "exam_name": record["exam_name"],
        "question_count": record["question_count"],
        "release_at": release_at.isoformat() if release_at else None,
        "time_locked": release_at is not None and not released,
        "released": released,
    }


@app.get("/api/exam/{paper_id}/shared-download")
def shared_paper_download(
    paper_id: str,
    share_token: str | None = Header(default=None, alias="X-Paper-Share-Token"),
):
    record = _get_shared_paper_record(paper_id, share_token)
    release_at = _shared_release_at(record["metadata"])

    if release_at is not None and datetime.now(timezone.utc) < release_at:
        seconds_remaining = max(
            1,
            int((release_at - datetime.now(timezone.utc)).total_seconds()),
        )
        audit.record(
            {
                "event": "SHARED_PAPER_ACCESS_BLOCKED",
                "paper_id": paper_id,
                "release_at": release_at.isoformat(),
                "reason": "TIME_LOCKED",
            }
        )
        raise HTTPException(
            status_code=423,
            detail=f"Paper is time-locked. Available in {seconds_remaining} seconds.",
        )

    try:
        encrypted_bytes = object_storage.get(record["storage_path"])
        pdf_bytes = security.decrypt_pdf(encrypted_bytes, record["metadata"])
        audit.record(
            {
                "event": "SHARED_PAPER_RELEASED",
                "paper_id": paper_id,
                "release_at": release_at.isoformat() if release_at else None,
            }
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={
                "Content-Disposition": f"attachment; filename=ExamPaper_{paper_id}.pdf",
                "Cache-Control": "no-store",
            },
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail="Paper download failed.") from exc

@app.get("/api/controller/test")
def controller_test(
    current_user=Depends(require_role("CONTROLLER"))
):
    return {
        "message": "Controller access granted",
        "user": current_user
    }
@app.post("/api/controller/paper-assignments")
def assign_paper_to_center(
    data: PaperAssignmentRequest,
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    if data.release_at.tzinfo is None:
        raise HTTPException(
            status_code=400,
            detail="release_at must include timezone",
        )
    requested_center_ids = list(dict.fromkeys(
        data.center_ids or ([data.center_id] if data.center_id is not None else [])
    ))
    if not requested_center_ids:
        raise HTTPException(status_code=400, detail="Choose at least one Sub-Center.")

    with psycopg.connect(settings.postgres_dsn) as conn:
        allowed_center_ids = managed_center_ids(conn, current_user)

        paper = conn.execute(
            """
            SELECT paper_id, metadata
            FROM secure_papers
            WHERE paper_id = %s
            """,
            (data.paper_id,),
        ).fetchone()

        if not paper:
            raise HTTPException(
                status_code=404,
                detail="Secure paper not found",
            )
        if current_user.get("role") == "MASTER_CENTER":
            paper_metadata = paper[1] or {}
            if str(paper_metadata.get("owner_center_id")) != str(current_user.get("center_id")):
                raise HTTPException(status_code=403, detail="You can only release papers generated by your Master Center.")

        centers = conn.execute(
            """
            SELECT id, name, code
            FROM exam_centers
            WHERE id = ANY(%s)
              AND is_active = TRUE
            """,
            (requested_center_ids,),
        ).fetchall()

        if len(centers) != len(requested_center_ids):
            raise HTTPException(
                status_code=404,
                detail="One or more selected centers were not found or are inactive.",
            )
        center_by_id = {center[0]: center for center in centers}
        if any(center_id not in allowed_center_ids for center_id in requested_center_ids):
            raise HTTPException(status_code=403, detail="You can only assign papers within your center tree.")
        if current_user.get("role") == "MASTER_CENTER" and current_user.get("center_id") in requested_center_ids:
            raise HTTPException(status_code=403, detail="Choose Sub-Centers under your Master Center.")

        assignments = []
        for center_id in requested_center_ids:
            row = conn.execute(
                """
                INSERT INTO paper_assignments
                    (paper_id, center_id, release_at, status)
                VALUES (%s, %s, %s, 'SCHEDULED')
                RETURNING id, paper_id, center_id, release_at, status
                """,
                (data.paper_id, center_id, data.release_at),
            ).fetchone()
            assignments.append(row)

        conn.commit()

    for center_id in requested_center_ids:
        audit.record(
            {
                "event": "PAPER_ASSIGNED",
                "paper_id": data.paper_id,
                "center_id": center_id,
                "release_at": data.release_at.isoformat(),
                "assigned_by": current_user.get("username"),
                "actor": current_user.get("username"),
            }
        )

    assignment_items = [
        {
            "assignment_id": row[0],
            "paper_id": row[1],
            "center_id": row[2],
            "release_at": row[3],
            "status": row[4],
        }
        for row in assignments
    ]
    center_items = [
        {"id": center_by_id[center_id][0], "name": center_by_id[center_id][1], "code": center_by_id[center_id][2]}
        for center_id in requested_center_ids
    ]
    return {
        "message": f"Paper assigned to {len(assignment_items)} center(s).",
        "assignments": assignment_items,
        "assignment": assignment_items[0],
        "centers": center_items,
        "center": center_items[0],
    }


@app.get("/api/controller/centers")
def get_registered_centers(
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    with psycopg.connect(settings.postgres_dsn) as conn:
        allowed_center_ids = sorted(managed_center_ids(conn, current_user))
        rows = conn.execute(
            """
            SELECT ec.id, ec.name, ec.code, ec.parent_center_id,
                   parent.name, ec.is_active, ec.created_at, ec.registration_status,
                   COALESCE(string_agg(DISTINCT u.username, ', '), '')
            FROM exam_centers ec
            LEFT JOIN exam_centers parent ON parent.id = ec.parent_center_id
            LEFT JOIN users u ON u.center_id = ec.id AND u.role IN ('CENTER_OFFICER', 'MASTER_CENTER')
            WHERE ec.id = ANY(%s)
            GROUP BY ec.id, parent.name
            ORDER BY ec.name
            """
            , (allowed_center_ids,)
        ).fetchall()
    return {
        "centers": [
            {
                "id": row[0],
                "name": row[1],
                "code": row[2],
                "parent_center_id": row[3],
                "parent_center_name": row[4],
                "is_active": row[5],
                "created_at": row[6],
                "registration_status": row[7],
                "officer_usernames": row[8],
            }
            for row in rows
        ]
    }


@app.get("/api/controller/secure-papers")
def get_secure_papers_for_assignment(
    current_user=Depends(require_master_admin),
):
    with psycopg.connect(settings.postgres_dsn) as conn:
        if current_user.get("role") == "MASTER_CENTER":
            rows = conn.execute(
                """
                SELECT paper_id, exam_name, question_count, created_at
                FROM secure_papers
                WHERE metadata->>'owner_center_id' = %s
                ORDER BY created_at DESC
                """,
                (str(current_user.get("center_id")),),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT paper_id, exam_name, question_count, created_at
                FROM secure_papers
                ORDER BY created_at DESC
                """
            ).fetchall()
    return {
        "papers": [
            {
                "paper_id": row[0],
                "exam_name": row[1],
                "question_count": row[2],
                "created_at": row[3],
            }
            for row in rows
        ]
    }


@app.get("/api/controller/paper-assignments")
def get_all_paper_assignments(
    current_user=Depends(require_master_admin),
):
    ensure_center_schema()
    with psycopg.connect(settings.postgres_dsn) as conn:
        allowed_center_ids = managed_center_ids(conn, current_user)
        rows = conn.execute(
            """
            SELECT pa.id, pa.paper_id, sp.exam_name, sp.question_count,
                   pa.center_id, ec.name, ec.code, ec.parent_center_id,
                   parent.name, pa.release_at, pa.status, pa.created_at
            FROM paper_assignments pa
            JOIN exam_centers ec ON ec.id = pa.center_id
            LEFT JOIN exam_centers parent ON parent.id = ec.parent_center_id
            LEFT JOIN secure_papers sp ON sp.paper_id = pa.paper_id
            ORDER BY pa.created_at DESC, pa.id DESC
            """
        ).fetchall()
    rows = [row for row in rows if row[4] in allowed_center_ids]
    return {
        "assignments": [
            {
                "assignment_id": row[0],
                "paper_id": row[1],
                "exam_name": row[2],
                "question_count": row[3],
                "center_id": row[4],
                "center_name": row[5],
                "center_code": row[6],
                "parent_center_id": row[7],
                "parent_center_name": row[8],
                "release_at": row[9],
                "status": row[10],
                "created_at": row[11],
            }
            for row in rows
        ]
    }


@app.get("/api/controller/audit-events")
def get_center_audit_events(
    center_id: int | None = None,
    limit: int = Query(default=300, ge=1, le=500),
    current_user=Depends(require_master_admin),
):
    """Show the full master audit or filter it to one center and its papers."""
    ensure_center_schema()
    with psycopg.connect(settings.postgres_dsn) as conn:
        allowed_center_ids = managed_center_ids(conn, current_user)
        center_rows = conn.execute(
            "SELECT id, name, code, parent_center_id FROM exam_centers"
        ).fetchall()
        assignment_rows = conn.execute(
            "SELECT paper_id, center_id FROM paper_assignments"
        ).fetchall()

    centers = {
        row[0]: {"name": row[1], "code": row[2], "parent_center_id": row[3]}
        for row in center_rows
    }
    if center_id is not None and center_id not in centers:
        raise HTTPException(status_code=404, detail="Exam center not found.")
    if center_id is not None and center_id not in allowed_center_ids:
        raise HTTPException(status_code=403, detail="You can only review audit events within your center tree.")

    visible_center_ids = {center_id} if center_id is not None else set()
    if center_id is not None:
        expanded = True
        while expanded:
            expanded = False
            for registered_id, center in centers.items():
                if center.get("parent_center_id") in visible_center_ids and registered_id in allowed_center_ids and registered_id not in visible_center_ids:
                    visible_center_ids.add(registered_id)
                    expanded = True

    paper_centers = {}
    for paper_id, assigned_center_id in assignment_rows:
        paper_centers.setdefault(paper_id, set()).add(assigned_center_id)

    filtered_events = []
    for event in audit.list_events(None):
        event_center_ids = set(paper_centers.get(event.get("paper_id"), set()))
        try:
            direct_center_id = int(event.get("center_id"))
        except (TypeError, ValueError):
            direct_center_id = None
        if direct_center_id is not None:
            event_center_ids.add(direct_center_id)
        if current_user.get("role") == "MASTER_CENTER":
            event_center_ids.intersection_update(allowed_center_ids)
            if not event_center_ids:
                continue
        if center_id is not None and not visible_center_ids.intersection(event_center_ids):
            continue

        item = dict(event)
        item["center_ids"] = sorted(event_center_ids)
        item["center_names"] = [
            centers[assigned_id]["name"]
            for assigned_id in sorted(event_center_ids)
            if assigned_id in centers
        ]
        filtered_events.append(item)

    filtered_events = filtered_events[:limit]

    return {
        "events": filtered_events,
        "center_id": center_id,
        "audit_source": "local audit mirror",
    }
@app.get("/api/exam/{paper_id}/security")
def get_security_metadata(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper metadata not found."
        )

    ensure_master_resource_access(record, current_user)

    metadata = record["metadata"]

    return {
        "paper_id": paper_id,
        "exam_name": record["exam_name"],
        "encryption_algorithm": metadata[
            "encryption_algorithm"
        ],
        "hash_algorithm": metadata[
            "hash_algorithm"
        ],
        "signature_algorithm": metadata[
            "signature_algorithm"
        ],
        "sha256_hash": metadata[
            "sha256_hash"
        ],
        "storage_reference": metadata[
            "storage_reference"
        ],
    }


@app.post("/api/exam/{paper_id}/verify")
def verify_secure_paper(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper metadata not found."
        )

    ensure_master_resource_access(record, current_user)

    try:
        encrypted_bytes = object_storage.get(
            record["storage_path"]
        )

        result = security.verify_package(
            encrypted_bytes,
            record["metadata"]
        )

        audit.record(
            {
                "event": "PAPER_VERIFIED",
                "actor": current_user.get("username"),
                "paper_id": paper_id,
                "valid": result["valid"],
                "sha256_hash": record["metadata"].get(
                    "sha256_hash"
                ),
            }
        )

        return result

    except Exception as exc:
        raise HTTPException(
            500,
            f"Verification failed: {exc}"
        )


@app.get("/api/exam/{paper_id}/secure-download")
def secure_download(
    paper_id: str,
    current_user=Depends(require_master_admin)
):
    """Verify signature/hash, decrypt in memory, and return the PDF to an authorized caller."""

    if current_user.get("role") == "MASTER_CENTER":
        raise HTTPException(
            status_code=403,
            detail="Master Centers cannot download decrypted question papers.",
        )

    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper not found."
        )

    ensure_master_resource_access(record, current_user)

    try:
        encrypted_bytes = object_storage.get(
            record["storage_path"]
        )

        pdf_bytes = security.decrypt_pdf(
            encrypted_bytes,
            record["metadata"]
        )

        output = ROOT / f"TEMP_DECRYPTED_{paper_id}.pdf"

        output.write_bytes(pdf_bytes)

        audit.record(
            {
                "event": "PAPER_DECRYPTED_FOR_DOWNLOAD",
                "actor": current_user.get("username"),
                "paper_id": paper_id,
            }
        )

        return FileResponse(
            output,
            media_type="application/pdf",
            filename="Suraksh_Question_Paper.pdf"
        )

    except Exception as exc:
        raise HTTPException(
            500,
            f"Secure download failed: {exc}"
        )


@app.get(
    "/api/exam/{paper_id}/timed-release",
    response_class=Response,
    responses={
        200: {
            "content": {
                "application/json": {},
                "application/pdf": {}
            },
            "description": "Encrypted package before release, decrypted PDF at release time"
        }
    }
)
def timed_release_download(
    paper_id: str,
    current_user=Depends(require_role("CENTER_OFFICER"))
):

    # 1. Get paper from secure_papers
    with psycopg.connect(settings.postgres_dsn) as conn:
        paper_row = conn.execute(
            """
            SELECT paper_id, storage_path, metadata
            FROM secure_papers
            WHERE paper_id = %s
            """,
            (paper_id,)
        ).fetchone()

    if not paper_row:
        audit.record(
            {
                "event": "PAPER_ACCESS_DENIED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
                "paper_id": paper_id,
                "reason": "PAPER_NOT_FOUND",
            }
        )
        raise HTTPException(
            status_code=404,
            detail="Secure paper metadata not found."
        )

    paper_id_db, storage_path, metadata_json = paper_row

    record = {
        "paper_id": paper_id_db,
        "storage_path": storage_path,
        "metadata": metadata_json,
    }

    # 2. Check center assignment
    center_id = current_user.get("center_id")

    with psycopg.connect(settings.postgres_dsn) as conn:
        assignment = conn.execute(
            """
            SELECT release_at, status
            FROM paper_assignments
            WHERE paper_id = %s
              AND center_id = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (paper_id, center_id)
        ).fetchone()

    if not assignment:
        audit.record(
            {
                "event": "PAPER_ACCESS_DENIED",
                "actor": current_user.get("username"),
                "center_id": center_id,
                "paper_id": paper_id,
                "reason": "NOT_ASSIGNED_TO_CENTER",
            }
        )
        raise HTTPException(
            status_code=403,
            detail="Paper is not assigned to this center"
        )

    release_at, status = assignment

    # Return only the ciphertext package before release. The AES key stays server-side.
    encrypted_bytes = object_storage.get(record["storage_path"])
    # 3. Release-time check
    now = datetime.now(timezone.utc)

    if release_at.tzinfo is None:
        release_at = release_at.replace(tzinfo=timezone.utc)

    if now < release_at:
        seconds_remaining = int(
            (release_at - now).total_seconds()
        )

        verification = security.verify_package(encrypted_bytes, record["metadata"])
        if not verification["valid"]:
            raise HTTPException(status_code=500, detail="Encrypted paper integrity check failed.")

        audit.record(
            {
                "event": "PAPER_ENCRYPTED_COPY_ACCESSED",
                "actor": current_user.get("username"),
                "center_id": center_id,
                "paper_id": paper_id,
                "release_at": release_at.isoformat(),
                "seconds_until_release": seconds_remaining,
            }
        )

        return Response(
            content=encrypted_bytes,
            media_type="application/json",
            headers={
                "Content-Disposition": "inline; filename=Suraksh_Encrypted_Question_Paper.json",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # 4. Decrypt only after the assigned release time.
    pdf_bytes = security.decrypt_pdf(
        encrypted_bytes,
        record["metadata"]
    )

    # 5. Audit
    audit.record({
        "event": "PAPER_RELEASED",
        "actor": current_user.get("username"),
        "paper_id": paper_id,
        "center_id": center_id,
        "release_at": release_at.isoformat(),
    })

    # 6. Return PDF
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition":
                "inline; filename=Suraksh_Question_Paper.pdf"
        }
    )   
@app.get("/api/center-officer/test")
def center_officer_test(
    current_user=Depends(require_role("CENTER_OFFICER"))
):
    return {
        "message": "Center Officer access granted",
        "user": current_user
    }
@app.get("/api/center/exam-papers")
def get_center_exam_papers(
    current_user=Depends(require_role("CENTER_OFFICER"))
):
    center_id = current_user.get("center_id")

    if not center_id:
        raise HTTPException(
            status_code=400,
            detail="Center not assigned to this user"
        )

    with psycopg.connect(settings.postgres_dsn) as conn:
        rows = conn.execute(
            """
            SELECT
                pa.id,
                pa.paper_id,
                sp.exam_name,
                sp.question_count,
                pa.release_at,
                pa.status
            FROM paper_assignments pa
            LEFT JOIN secure_papers sp
                ON sp.paper_id = pa.paper_id
            WHERE pa.center_id = %s
            ORDER BY pa.release_at ASC
            """,
            (center_id,)
        ).fetchall()

    return {
        "center_id": center_id,
        "exam_papers": [
            {
                "assignment_id": row[0],
                "paper_id": row[1],
                "exam_name": row[2],
                "question_count": row[3],
                "release_at": row[4],
                "status": row[5],
            }
            for row in rows
        ],
    }
@app.post("/api/face/enroll")
async def enroll_face(
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
):
    allowed_roles = {"CONTROLLER", "MASTER_CENTER", "CENTER_OFFICER"}

    if current_user.get("role") not in allowed_roles:
        raise HTTPException(
            status_code=403,
            detail="Face enrollment is not allowed for this role",
        )

    try:
        image_bytes = await file.read()

        if not image_bytes:
            raise ValueError("No image received")

        face_encoding = encode_face(image_bytes)

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    user_id = current_user["sub"]

    with psycopg.connect(settings.postgres_dsn) as conn:
        result = conn.execute(
            """
            UPDATE users
            SET face_embedding = %s
            WHERE id = %s
            RETURNING username
            """,
            (
                json.dumps(face_encoding),
                int(user_id),
            ),
        ).fetchone()

        conn.commit()

    if not result:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    audit.record(
        {
            "event": "FACE_ENROLLED",
            "actor": current_user.get("username"),
            "center_id": current_user.get("center_id"),
            "user_id": user_id,
        }
    )

    return {
        "message": "Face enrolled successfully",
        "username": result[0],
        "role": current_user.get("role"),
    }
@app.post("/api/face/liveness")
async def verify_liveness(
    files: list[UploadFile] = File(...),
    current_user=Depends(get_current_user),
):
    if current_user.get("role") not in {
        "CONTROLLER",
        "MASTER_CENTER",
        "CENTER_OFFICER",
    }:
        raise HTTPException(
            status_code=403,
            detail="Liveness verification is not allowed for this role",
        )

    if len(files) < 3:
        raise HTTPException(
            status_code=400,
            detail="At least 3 frames are required",
        )

    frame_bytes_list = []

    for file in files[:5]:
        image_bytes = await file.read()

        if not image_bytes:
            raise HTTPException(
                status_code=400,
                detail="Empty camera frame received",
            )

        frame_bytes_list.append(image_bytes)

    result = check_liveness(frame_bytes_list)

    if not result["live"]:
        audit.record(
            {
                "event": "LIVENESS_CHECK_FAILED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
                "reason": result["reason"],
            }
        )
        raise HTTPException(
            status_code=403,
            detail={
                "message": "Liveness verification failed",
                "reason": result["reason"],
                "movement_score": result.get("movement_score"),
            },
        )

    return {
        "live": True,
        "message": "Liveness verification successful",
        "movement_score": result.get("movement_score"),
    }
@app.post("/api/face/verify")
async def verify_face(
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
):
    try:
        image_bytes = await file.read()

        captured_encoding = encode_face(image_bytes)

    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail=str(exc),
        )

    user_id = int(current_user["sub"])

    with psycopg.connect(settings.postgres_dsn) as conn:
        row = conn.execute(
            """
            SELECT face_embedding
            FROM users
            WHERE id = %s
              AND is_active = TRUE
            """,
            (user_id,),
        ).fetchone()

    if not row or not row[0]:
        audit.record(
            {
                "event": "FACE_NOT_ENROLLED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
            }
        )
        raise HTTPException(
            status_code=400,
            detail="Face is not enrolled",
        )

    stored_encoding = row[0]

    result = compare_faces(
        stored_encoding,
        captured_encoding,
    )

    if not result["matched"]:
        audit.record(
            {
                "event": "FACE_VERIFICATION_FAILED",
                "actor": current_user.get("username"),
                "center_id": current_user.get("center_id"),
            }
        )
        raise HTTPException(
            status_code=403,
            detail="Face verification failed",
        )

    audit.record(
        {
            "event": "FACE_VERIFIED",
            "actor": current_user.get("username"),
            "center_id": current_user.get("center_id"),
        }
    )

    return {
        "verified": True,
        "message": "Face verification successful",
        "distance": result["distance"],
    }
