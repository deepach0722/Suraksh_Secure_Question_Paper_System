-- Additive metadata for envelope-encrypted question-bank source objects.
-- Existing source_path values and files are deliberately left unchanged.
ALTER TABLE question_banks
    ADD COLUMN IF NOT EXISTS source_security_metadata JSONB;
