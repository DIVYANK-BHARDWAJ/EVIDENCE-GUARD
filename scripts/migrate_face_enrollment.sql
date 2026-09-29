-- Forward-only Face ID request tables. Does not drop users or face_profiles.

CREATE TABLE IF NOT EXISTS face_enrollment_requests (
    id SERIAL PRIMARY KEY,
    request_id VARCHAR NOT NULL UNIQUE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    status VARCHAR NOT NULL DEFAULT 'pending',
    created_at TIMESTAMP,
    updated_at TIMESTAMP,
    expires_at TIMESTAMP NOT NULL,
    reviewed_at TIMESTAMP,
    reviewed_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    rejection_reason TEXT,
    consent_confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    sample_count INTEGER NOT NULL DEFAULT 0,
    embedding BYTEA,
    embedding_dimension INTEGER,
    model_name VARCHAR,
    model_version VARCHAR,
    detector_name VARCHAR,
    encrypted BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS ix_face_enrollment_requests_request_id ON face_enrollment_requests (request_id);
CREATE INDEX IF NOT EXISTS ix_face_enrollment_requests_user_id ON face_enrollment_requests (user_id);
CREATE INDEX IF NOT EXISTS ix_face_enrollment_requests_status ON face_enrollment_requests (status);

CREATE TABLE IF NOT EXISTS face_enrollment_samples (
    id SERIAL PRIMARY KEY,
    request_pk INTEGER NOT NULL REFERENCES face_enrollment_requests(id) ON DELETE CASCADE,
    sample_index INTEGER NOT NULL,
    storage_path VARCHAR NOT NULL,
    checksum VARCHAR NOT NULL,
    created_at TIMESTAMP,
    deleted_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_face_enrollment_samples_request_pk ON face_enrollment_samples (request_pk);

ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS enrolled_by_admin_id INTEGER;
ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS source_request_id VARCHAR;
