-- These are saved choices, not routing grants. A removed deployment leaves its
-- UUID in the set so operators can repair it without losing their instructions.
CREATE TABLE IF NOT EXISTS model_sets (
    id uuid PRIMARY KEY,
    org_id varchar NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    name varchar(80) NOT NULL CHECK (length(btrim(name)) > 0),
    mode text NOT NULL CHECK (mode IN ('voice', 'review', 'compare')),
    primary_id uuid NOT NULL,
    secondary_id uuid,
    transcription_id uuid,
    speech_id uuid,
    instructions varchar(2000) NOT NULL,
    temperature double precision NOT NULL CHECK (temperature BETWEEN 0 AND 2),
    max_tokens integer NOT NULL CHECK (max_tokens BETWEEN 1 AND 4096),
    voice varchar(64) NOT NULL CHECK (length(btrim(voice)) > 0),
    timeout_seconds integer NOT NULL CHECK (timeout_seconds BETWEEN 5 AND 180),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    UNIQUE (org_id, name),
    CHECK (
        (mode = 'voice' AND secondary_id IS NULL
         AND transcription_id IS NOT NULL AND speech_id IS NOT NULL)
        OR (mode IN ('review', 'compare') AND secondary_id IS NOT NULL
            AND secondary_id <> primary_id AND transcription_id IS NULL AND speech_id IS NULL)
    )
);
