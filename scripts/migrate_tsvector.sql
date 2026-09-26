-- Add tsvector column
ALTER TABLE audio_transcripts ADD COLUMN text_search_vector tsvector;

-- Update the column using the existing text
UPDATE audio_transcripts SET text_search_vector = to_tsvector('english', coalesce(text, ''));

-- Create GIN index for fast search
CREATE INDEX ix_audio_transcripts_text_search_vector ON audio_transcripts USING gin(text_search_vector);

-- Create trigger to automatically update tsvector on insert/update
CREATE OR REPLACE FUNCTION update_audio_tsvector() RETURNS trigger AS $$
BEGIN
  NEW.text_search_vector := to_tsvector('english', coalesce(NEW.text, ''));
  RETURN NEW;
END
$$ LANGUAGE plpgsql;

CREATE TRIGGER trigger_update_audio_tsvector
BEFORE INSERT OR UPDATE ON audio_transcripts
FOR EACH ROW EXECUTE FUNCTION update_audio_tsvector();
