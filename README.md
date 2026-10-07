# Suraksh — Question Paper Generation + Encryption + Secure Storage

This version extends the random MCQ question-paper generator with the security/storage stage:

```text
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
Encrypted PDF → MinIO
Metadata      → PostgreSQL
Audit event   → Hyperledger Fabric gateway (optional)
               or local append-only JSONL fallback
```

## Security implementation

### 1. AES-256-GCM
The generated PDF is encrypted with a fresh random AES-256 key and nonce. The original plaintext PDF is deleted after successful secure storage.

### 2. SHA-256
The complete encrypted package is hashed. This hash is stored as metadata and used for integrity verification.

### 3. ECDSA
An ECDSA P-256 key pair is generated once. The SHA-256 digest is signed with the ECDSA private key. Verification uses the public key.

### 4. AES-key protection
The AES-256 key is wrapped using RSA-4096-OAEP-SHA256. The RSA private key is kept locally for this development implementation. For production, move private keys to a KMS/HSM.

### 5. MinIO
The encrypted question paper is stored as:

```text
question-papers/<paper_id>/encrypted_question_paper.bin
```

The plaintext PDF is not stored in MinIO.

### 6. PostgreSQL
Metadata is stored in `secure_papers`, including paper ID, hash, signature, wrapped AES key, algorithm names and storage reference. If PostgreSQL is unavailable during local development, the app falls back to `storage/metadata.json`.

### 7. Hyperledger Fabric
Set `FABRIC_AUDIT_URL` to an HTTP endpoint backed by your Hyperledger Fabric gateway/chaincode integration. Security events are POSTed there. If it is blank, the app records an append-only JSONL audit ledger at `storage/audit_ledger.jsonl` so the project remains runnable without a Fabric network.

## Run infrastructure

From the project root:

```bash
docker compose up -d
```

MinIO console: `http://localhost:9001`

PostgreSQL: `localhost:5432`

## Backend

```bash
cd backend
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --reload --port 8000
```

## Frontend

```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`.

## API flow

1. `POST /api/question-bank/upload`
2. `POST /api/exam/generate`
3. `POST /api/exam/{paper_id}/generate-pdf`
4. `POST /api/exam/{paper_id}/secure`
5. `GET /api/exam/{paper_id}/security`
6. `POST /api/exam/{paper_id}/verify`
7. `GET /api/exam/{paper_id}/secure-download`

## Important security note

This is a project/demo implementation. The RSA and ECDSA private keys are stored as PEM files under `backend/storage/keys`. For a production examination system, use a KMS/HSM, authenticated institute/exam-center identities, access control, key rotation, TLS, and a real Hyperledger Fabric gateway/chaincode deployment.

## Input limitations

The existing question extractor supports numbered questions in PPTX text boxes and text-based PDFs. Image-only/scanned documents still require OCR.
