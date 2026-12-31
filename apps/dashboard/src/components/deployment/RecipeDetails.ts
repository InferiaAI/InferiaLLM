export { RecipeDetails } from "./RecipeDetailsView";

export type Recipe = {
  id: string;
  digest: string;
  name: string;
  model: string;
  revision: string;
  model_type: string;
  engine?: string;
  source?: "endpoint" | "weights" | "release";
  replicas: number;
  gpu_per_replica: number;
  settings: Record<string, string | number | boolean>;
  evidence: string | null;
};

export function validRecipe(item: Recipe): boolean {
  return item && [item.id, item.name, item.model, item.revision, item.model_type].every(value =>
    typeof value === "string" && value.trim()) && /^[a-f0-9]{64}$/.test(item.digest) &&
    (!item.source || ["endpoint", "weights", "release"].includes(item.source)) &&
    (!item.engine || typeof item.engine === "string") && (item.evidence == null || typeof item.evidence === "string") &&
    [item.replicas, item.gpu_per_replica].every(value => Number.isSafeInteger(value) && value > 0) &&
    item.settings && typeof item.settings === "object" && !Array.isArray(item.settings) &&
    Object.values(item.settings).every(value => ["string", "number", "boolean"].includes(typeof value));
}
