-- A NULL scope identifies organization-wide permissions. Record the former
-- deployment separately so a revoked key can still be traced after deletion.
ALTER TABLE public.api_keys ADD COLUMN IF NOT EXISTS retired_deployment_id uuid;

CREATE OR REPLACE FUNCTION public.retire_deployment_key() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.is_active := FALSE;
    NEW.retired_deployment_id := OLD.deployment_id;
    RETURN NEW;
END;
$$;

-- Protect both explicit detachment and legacy ON DELETE SET NULL actions.
DROP TRIGGER IF EXISTS retire_deployment_key ON public.api_keys;
CREATE TRIGGER retire_deployment_key
BEFORE UPDATE OF deployment_id ON public.api_keys
FOR EACH ROW WHEN (OLD.deployment_id IS NOT NULL AND NEW.deployment_id IS NULL)
EXECUTE FUNCTION public.retire_deployment_key();

-- A pool finalizer or a model registry cascade can bypass the HTTP handlers.
-- Remove scoped rows before any dependent FK can widen their scope.
CREATE OR REPLACE FUNCTION public.remove_deployment_access() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM public.policies WHERE deployment_id = OLD.deployment_id;
    UPDATE public.api_keys SET is_active = FALSE, deployment_id = NULL
        WHERE deployment_id = OLD.deployment_id;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS remove_deployment_access ON public.model_deployments;
CREATE TRIGGER remove_deployment_access
BEFORE DELETE ON public.model_deployments
FOR EACH ROW EXECUTE FUNCTION public.remove_deployment_access();

CREATE INDEX IF NOT EXISTS idx_api_keys_deployment_id
    ON public.api_keys (deployment_id) WHERE deployment_id IS NOT NULL;
