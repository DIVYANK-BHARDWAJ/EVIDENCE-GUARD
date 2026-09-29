-- Forward-only account suspension and deletion lookup. Does not drop evidence.

ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_at TIMESTAMP;
ALTER TABLE users ADD COLUMN IF NOT EXISTS suspended_by_admin_id INTEGER;

CREATE TABLE IF NOT EXISTS deleted_account_tombstones (
    id SERIAL PRIMARY KEY,
    username_fingerprint VARCHAR NOT NULL,
    email_fingerprint VARCHAR,
    deleted_at TIMESTAMP NOT NULL,
    deleted_by_admin_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    deleted_by_username VARCHAR,
    original_role VARCHAR,
    superseded_at TIMESTAMP
);

CREATE INDEX IF NOT EXISTS ix_deleted_account_tombstones_username_fingerprint ON deleted_account_tombstones (username_fingerprint);
CREATE INDEX IF NOT EXISTS ix_deleted_account_tombstones_email_fingerprint ON deleted_account_tombstones (email_fingerprint);
