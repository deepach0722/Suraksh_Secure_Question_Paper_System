# Key management

## Development provider

The development provider is for local use only. Paper bytes are encrypted with a
fresh 256-bit AES-256-GCM data key. That data key is RSA-OAEP wrapped (SHA-256,
MGF1 SHA-256) using a 4096-bit RSA wrapping key. The signing key is ECDSA
P-256/SHA-256. Encrypted private-key files use AES-256-GCM with keys derived
from `DEVELOPMENT_KEY_SECRET` using HKDF-SHA-256 and purpose-separated info.
Private key files, manifests, and key directories are restricted to the service
account and owner-only permissions on POSIX systems.

The master development secret is not stored with the encrypted private keys.
Back it up through the operator's secret manager or an encrypted offline
recovery process. Losing both the secret and a usable encrypted key backup
permanently prevents access to affected papers. A backup must never contain
plaintext private keys or data-encryption keys.

Legacy plaintext PEM keys are never imported during application startup. The
explicit utility defaults to a non-mutating dry run:
`APP_ENV=development python -m app.migrate_legacy_keys --source-dir ./storage/keys`.
Only after independently confirming that the keys are development-only and do
not support production papers may an operator run with `--apply
--confirm-provenance`. The command verifies private/public identity, writes and
loads encrypted copies, exercises RSA wrap/unwrap and ECDSA sign/verify, and
retains all plaintext originals. It does not connect to a database or external
service. Originals must be preserved in a protected backup until paper
dependencies are independently checked; this utility has no plaintext-removal
mode. A failed or interrupted import leaves originals intact and any completed
encrypted copies are safe to verify or retry. Protect a separate copy of the
development secret through the operator's secret manager or encrypted offline
recovery process.

This checkout still has two legacy plaintext private PEM files in
`backend/storage/keys` (RSA and ECDSA). They remain unresolved and must not be
changed or migrated without independently established development-only
provenance and paper dependencies. The current local development database is
available and contains no paper or question-bank rows, but an empty database is
not evidence that these keys have no historical dependencies.

The local storage tree also contains historical plaintext PDFs/PPTX files and
four `TEMP_DECRYPTED_` PDFs (observed mode 0644). The database currently has no
question-bank source references. These files were only inventoried: none were
opened for content inspection, encrypted, removed, or treated as dependency
free. Preserve them until provenance, backups, and references can be checked.

## Rotation and recovery

`POST /api/controller/key-rotation` requires a `CONTROLLER` access token. Add
`?dry_run=true` to inventory envelopes without changing the keyring or rows.
The development provider creates and verifies a new RSA wrapping-key version.
The backend rotates secure-paper metadata, uploaded source-file envelopes,
question-content envelopes, and classification-attempt envelopes. It updates
wrapped keys and key-version metadata only; ciphertext and nonces stay intact.
Paper signatures are regenerated because they bind the wrapping-key version.

Rotation uses a PostgreSQL session advisory lock, row locks and committed
batches. Batch progress is audit logged. If interrupted after activating a new
key, a later invocation detects old-version envelopes and resumes the active
version. Previous private-key versions remain retained. Database changes and a
local filesystem keyring cannot form one distributed transaction: if database
work fails, the newly active key remains installed and previous versions remain
usable, so the operation can be retried. Review the dry-run inventory and audit
events before retiring any key; retirement is not automatic.

Recovery is an authorized service operation that verifies the paper package,
unwraps its data key internally, decrypts the PDF, and writes an audit record.
It does not export a data key or private key through an API. Authorization is
provided by the caller's paper-access policy. The service cannot recover data
if all usable wrapping-key versions and protected backups are lost.

## Production KMS/HSM requirement

No real KMS or HSM adapter is configured in this repository. Production refuses
the development provider and fails closed without an injected adapter. A
production adapter must implement `ensure_keys`,
`active_wrapping_key_version`, `encrypt_data_key(key, key_version=...)`,
`decrypt_data_key(key, key_version=...)`, `rewrap_data_key(old_wrapped,
old_version, new_version)`, `rotate_wrapping_key`, `sign_digest`,
`verify_digest`, `load_ecdsa_public`, and `load_rsa_public`. It must keep private
keys non-exportable and enforce its own authorization, version retention,
audit, backup, and disaster-recovery policies. Integrating a cloud provider
requires choosing the provider, provisioning key resources and IAM permissions,
and supplying deployment credentials; none are available/configured here.

Do not delete a wrapping-key version while any stored paper metadata refers to
it. Key rotation must be followed by a dependency inventory and a separately
approved retirement process.
