const percent = new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 3 });
const count = new Intl.NumberFormat("en-US");

// With large traffic volumes, rounding can turn real failures into a perfect score.
export function share(good: number, total: number) {
  if (!total) return "—";
  const result = percent.format(good / total);
  if (good < total && result === "100%") return ">99.999%";
  if (good > 0 && result === "0%") return "<0.001%";
  return result;
}

export function failureBreakdown(failures: number, limited?: number, errors?: number) {
  if (!failures || limited == null || errors == null) return "";
  const other = failures - limited - errors;
  return count.format(limited) + " rate limited · " + count.format(errors) +
    (errors === 1 ? " server error" : " server errors") + (other > 0 ? " · " + count.format(other) + " other" : "");
}
