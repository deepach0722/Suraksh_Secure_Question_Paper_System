# Suraksh — Question Paper Generation + Encryption + Secure Storage

This version extends the random MCQ question-paper generator with the security and secure-storage stage:

PPTX/PDF Question Bank
        ↓
Extract existing questions
        ↓
Randomly select N questions
        ↓
Generate Question Paper PDF
        ↓
AES-256-GCM Encryption
        ↓
SHA-256 Hash
        ↓
ECDSA P-256 Digital Signature
        ↓
RSA-4096 OAEP protection of AES key
        ↓
Encrypted PDF → Supabase Storage
Metadata      → Supabase PostgreSQL
Audit event   → Hyperledger Fabric gateway (optional)
               or local append-only JSONL fallback


## Security implementation

### 1. AES-256-GCM

The generated PDF is encrypted with a fresh random AES-256 key and nonce. The original plaintext PDF is deleted after successful secure storage.

### 2. SHA-256

The complete encrypted package is hashed. This hash is stored as metadata and used for integrity verification.

### 3. ECDSA

An ECDSA P-256 key pair is generated once. The SHA-256 digest is signed with the ECDSA private key. Verification uses the public key.

### 4. AES-key protection

The AES-256 key is wrapped using RSA-4096-OAEP-SHA256. The RSA private key is kept locally for this development implementation. For production, move private keys to a KMS/HSM.

### 5. Supabase Storage

The encrypted question paper is stored in the private `encrypted-papers` Supabase Storage bucket.

Storage reference:

supabase://encrypted-papers/<paper_id>/encrypted_question_paper.bin

The plaintext PDF is not stored in Supabase Storage.

### 6. Supabase PostgreSQL

Metadata is stored in the `secure_papers` table, including:

- Paper ID
- Exam name
- Question count
- Source question numbers
- Storage reference
- Security metadata
- Creation timestamp

### 7. Hyperledger Fabric

Set `FABRIC_AUDIT_URL` to an HTTP endpoint backed by the Hyperledger Fabric gateway/chaincode integration.

If it is blank, the application records an append-only JSONL audit ledger at:

storage/audit_ledger.jsonl


## Environment Configuration

Create `backend/.env`:

STORAGE_DIR=./storage
CORS_ORIGINS=http://localhost:5173

SUPABASE_URL=<your-supabase-url>
SUPABASE_KEY=<your-supabase-service-role-key>
SUPABASE_BUCKET=encrypted-papers

POSTGRES_DSN=<your-supabase-postgresql-connection-string>

FABRIC_AUDIT_URL=

Do not commit `.env` or secret keys to GitHub.


## Run Infrastructure

The project uses:

- Supabase PostgreSQL for metadata
- Supabase Storage for encrypted question papers
- Hyperledger Fabric for optional audit integration

No local PostgreSQL container is required. Supabase provides PostgreSQL and Storage.


## Backend

cd backend
python3 -m venv venv
source venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload


## Frontend

cd frontend
npm install
npm run dev

Open:

http://localhost:5173


## API Flow

1. `POST /api/question-bank/upload`
2. `POST /api/exam/generate`
3. `POST /api/exam/{paper_id}/generate-pdf`
4. `POST /api/exam/{paper_id}/secure`
5. `GET /api/exam/{paper_id}/security`
6. `POST /api/exam/{paper_id}/verify`
7. `GET /api/exam/{paper_id}/secure-download`


## Important Security Note

This is a project/demo implementation. The RSA and ECDSA private keys are stored as PEM files under `backend/storage/keys`.

For a production examination system, use a KMS/HSM, authenticated institute/exam-center identities, access control, key rotation, TLS, and a real Hyperledger Fabric gateway/chaincode deployment.


## Input Limitations

The existing question extractor supports numbered questions in PPTX text boxes and text-based PDFs. Image-only/scanned documents still require OCR.