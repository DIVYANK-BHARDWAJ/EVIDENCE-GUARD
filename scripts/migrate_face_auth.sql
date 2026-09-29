-- Operator face-authentication templates.
-- Safe to re-run: existing rows and the users table are left in place.
-- These templates are for login only. Do not join them to video evidence.

CREATE TABLE IF NOT EXISTS face_profiles (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    embedding BYTEA NOT NULL,
    embedding_dimension INTEGER NOT NULL,
    model_name VARCHAR NOT NULL,
    model_version VARCHAR NOT NULL,
    detector_name VARCHAR NOT NULL,
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW(),
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    enrollment_sample_count INTEGER NOT NULL,
    encrypted BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS ix_face_profiles_user_id ON face_profiles(user_id);
