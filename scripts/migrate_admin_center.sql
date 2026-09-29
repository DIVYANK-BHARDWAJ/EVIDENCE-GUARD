-- Forward-only admin control center columns and tables.
-- Does not drop users, videos, or face templates.

ALTER TABLE face_profiles ADD COLUMN IF NOT EXISTS enrolled_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL;

CREATE TABLE IF NOT EXISTS cameras (
    id SERIAL PRIMARY KEY,
    camera_id VARCHAR NOT NULL UNIQUE,
    name VARCHAR NOT NULL,
    description TEXT,
    location_label VARCHAR,
    status VARCHAR DEFAULT 'active',
    created_at TIMESTAMP,
    updated_at TIMESTAMP,
    created_by VARCHAR,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE INDEX IF NOT EXISTS ix_cameras_camera_id ON cameras (camera_id);
CREATE INDEX IF NOT EXISTS ix_cameras_name ON cameras (name);
CREATE INDEX IF NOT EXISTS ix_cameras_status ON cameras (status);

CREATE TABLE IF NOT EXISTS user_camera_access (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    camera_id INTEGER NOT NULL REFERENCES cameras(id) ON DELETE CASCADE,
    permission VARCHAR NOT NULL,
    created_at TIMESTAMP,
    created_by VARCHAR,
    CONSTRAINT uq_user_camera_access UNIQUE (user_id, camera_id)
);
