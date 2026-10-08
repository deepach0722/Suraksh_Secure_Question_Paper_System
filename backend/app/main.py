from pathlib import Path
from uuid import uuid4
import json
from datetime import datetime,timezone
from fastapi import File, UploadFile
from fastapi import FastAPI, UploadFile, File, HTTPException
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
from .services.auth import verify_password, create_access_token, decode_access_token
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

    try:
        return decode_access_token(credentials.credentials)
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token"
        )
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        x.strip()
        for x in settings.cors_origins.split(",")
    ],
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
class PaperAssignmentRequest(BaseModel):
    paper_id: str
    center_id: int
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
    current_user=Depends(require_role("CONTROLLER"))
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
    current_user=Depends(require_role("CONTROLLER"))
):
    bank = question_banks.get(bank_id)

    if not bank:
        raise HTTPException(
            404,
            "Question bank not found."
        )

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
            SELECT id, username, password_hash, role, center_id, is_active
            FROM users
            WHERE username = %s
            """,
            (data.username,),
        ).fetchone()

    if not row:
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password",
        )

    user_id, username, password_hash, role, center_id, is_active = row

    if not is_active:
        raise HTTPException(
            status_code=403,
            detail="User account is inactive",
        )

    if not verify_password(data.password, password_hash):
        raise HTTPException(
            status_code=401,
            detail="Invalid username or password",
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
        },
    }


@app.post("/api/exam/generate")
def generate_question_paper(
    request: GenerateRequest,
    
    current_user=Depends(require_role("CONTROLLER"))
):
    bank = question_banks.get(request.bank_id)

    if not bank:
        raise HTTPException(
            404,
            "Question bank not found."
        )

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
    }

    return {
        "paper_id": paper_id,
        "exam_name": request.exam_name,
        "question_count": len(selected_questions),
        "questions": [
            {
                "number": i + 1,
                "source_question": n,
                "text": q,
                "formatted": parse_question(q),
            }
            for i, (n, q) in enumerate(
                zip(selected_numbers, selected_questions)
            )
        ],
    }


@app.post("/api/exam/{paper_id}/generate-pdf")
def generate_question_paper_pdf(
    paper_id: str,
    current_user=Depends(require_role("CONTROLLER"))
):
    paper = generated_papers.get(paper_id)

    if not paper:
        raise HTTPException(
            404,
            "Generated paper not found."
        )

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
    current_user=Depends(require_role("CONTROLLER"))
):
    paper = generated_papers.get(paper_id)

    if not paper or "pdf_path" not in paper:
        raise HTTPException(
            404,
            "PDF has not been generated."
        )

    return FileResponse(
        paper["pdf_path"],
        media_type="application/pdf",
        filename="Suraksh_Question_Paper.pdf"
    )


@app.post("/api/exam/{paper_id}/secure")
def secure_question_paper(
    paper_id: str,
    current_user=Depends(require_role("CONTROLLER"))
):
    """Encrypt, hash, sign, wrap AES key, store, and audit a generated PDF."""

    paper = generated_papers.get(paper_id)

    if not paper:
        raise HTTPException(
            404,
            "Generated paper not found."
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

        object_name = (
            f"{paper_id}/encrypted_question_paper.bin"
        )

        storage_ref = object_storage.put(
            object_name,
            encrypted_bytes
        )

        secure_metadata["storage_reference"] = storage_ref
        secure_metadata["object_name"] = object_name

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
                "paper_id": paper_id,
                "sha256_hash": secure_metadata["sha256_hash"],
                "storage_reference": storage_ref,
            }
        )

        # Remove plaintext after successful secure storage.
        Path(paper["pdf_path"]).unlink(
            missing_ok=True
        )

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
            "audit": audit_result,
        }

    except Exception as exc:
        raise HTTPException(
            500,
            f"Security processing failed: {exc}"
        )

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
    current_user=Depends(require_role("CONTROLLER")),
):
    if data.release_at.tzinfo is None:
        raise HTTPException(
            status_code=400,
            detail="release_at must include timezone",
        )

    with psycopg.connect(settings.postgres_dsn) as conn:

        # Check paper exists
        paper = conn.execute(
            """
            SELECT paper_id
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

        # Check center exists
        center = conn.execute(
            """
            SELECT id, name, code
            FROM exam_centers
            WHERE id = %s
              AND is_active = TRUE
            """,
            (data.center_id,),
        ).fetchone()

        if not center:
            raise HTTPException(
                status_code=404,
                detail="Exam center not found",
            )

        # Create assignment
        row = conn.execute(
            """
            INSERT INTO paper_assignments
                (paper_id, center_id, release_at, status)
            VALUES
                (%s, %s, %s, 'SCHEDULED')
            RETURNING id, paper_id, center_id, release_at, status
            """,
            (
                data.paper_id,
                data.center_id,
                data.release_at,
            ),
        ).fetchone()

        conn.commit()

    audit.record(
        {
            "event": "PAPER_ASSIGNED",
            "paper_id": data.paper_id,
            "center_id": data.center_id,
            "release_at": data.release_at.isoformat(),
            "assigned_by": current_user.get("username"),
        }
    )

    return {
        "message": "Paper assigned successfully",
        "assignment": {
            "assignment_id": row[0],
            "paper_id": row[1],
            "center_id": row[2],
            "release_at": row[3],
            "status": row[4],
        },
        "center": {
            "id": center[0],
            "name": center[1],
            "code": center[2],
        },
    }
@app.get("/api/exam/{paper_id}/security")
def get_security_metadata(
    paper_id: str,
    current_user=Depends(require_role("CONTROLLER"))
):
    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper metadata not found."
        )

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
    current_user=Depends(require_role("CONTROLLER"))
):
    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper metadata not found."
        )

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
    current_user=Depends(require_role("CONTROLLER"))
):
    """Verify signature/hash, decrypt in memory, and return the PDF to an authorized caller."""

    record = metadata_store.get(paper_id)

    if not record:
        raise HTTPException(
            404,
            "Secure paper not found."
        )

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
                "application/pdf": {}
            },
            "description": "Decrypted question paper PDF"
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
        raise HTTPException(
            status_code=403,
            detail="Paper is not assigned to this center"
        )

    release_at, status = assignment

    # 3. Release-time check
    now = datetime.now(timezone.utc)

    if release_at.tzinfo is None:
        release_at = release_at.replace(tzinfo=timezone.utc)

    if now < release_at:
        seconds_remaining = int(
            (release_at - now).total_seconds()
        )

        raise HTTPException(
            status_code=423,
            detail=f"Paper is time-locked. Available in {seconds_remaining} seconds."
        )

    # 4. Get encrypted PDF
    encrypted_bytes = object_storage.get(
        record["storage_path"]
    )

    # 5. Decrypt
    pdf_bytes = security.decrypt_pdf(
        encrypted_bytes,
        record["metadata"]
    )

    # 6. Audit
    audit.record({
        "event": "PAPER_RELEASED",
        "paper_id": paper_id,
        "center_id": center_id,
        "release_at": release_at.isoformat(),
    })

    # 7. Return PDF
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
    allowed_roles = {"CONTROLLER", "CENTER_OFFICER"}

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
        raise HTTPException(
            status_code=403,
            detail="Face verification failed",
        )

    return {
        "verified": True,
        "message": "Face verification successful",
        "distance": result["distance"],
    }