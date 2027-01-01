-- NULL preserves access to every distributor offer for existing partners.
-- An explicit selection is always intersected with the current site catalog.
ALTER TABLE inferia_hosted.accounts ADD COLUMN IF NOT EXISTS model_ids text[]
    CHECK (model_ids IS NULL OR (
        kind = 'distributor' AND array_ndims(model_ids) = 1
        AND cardinality(model_ids) BETWEEN 1 AND 256
        AND array_position(model_ids, NULL) IS NULL
    ));

CREATE TABLE IF NOT EXISTS inferia_hosted.distributor_access (
    event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES inferia_hosted.accounts,
    operator_id text NOT NULL,
    model_ids text[],
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
