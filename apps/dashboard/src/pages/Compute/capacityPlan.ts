export const empty = {
  hosts: "", devices: "", width: "", reserve: "",
  rate: "", utilization: "", demand: "", gateway: "",
  gpuCost: "", sales: "", inputTokens: "", outputTokens: "", inputPrice: "", outputPrice: "",
};
export const example = {
  hosts: "100", devices: "8", width: "4", reserve: "5",
  rate: "2.5", utilization: "80", demand: "3", gateway: "400",
  gpuCost: "1.80", sales: "192", inputTokens: "1000", outputTokens: "250", inputPrice: "1", outputPrice: "6",
};
export type Field = keyof typeof empty;
export const isDecimal = (key: Field) =>
  ["rate", "demand", "gateway", "gpuCost", "sales", "inputPrice", "outputPrice"].includes(key);

// Integer millionths keep user estimates exact at whole-user boundaries.
function rate(text: string) {
  const [integer, fraction = ""] = text.split(".");
  return BigInt(integer + fraction.padEnd(6, "0"));
}

export function format(value: bigint, decimals = 0) {
  const scale = 10n ** BigInt(decimals);
  const fraction = (value % scale).toString().padStart(decimals, "0").replace(/0+$/, "");
  return (value / scale).toLocaleString("en-US") + (fraction ? "." + fraction : "");
}

function parser(values: typeof empty) {
  const errors: Partial<Record<Field, string>> = {};
  function read(key: Field) {
    const text = values[key].trim();
    if (!text) return null;
    if (text.length > 16) {
      errors[key] = "Enter up to 16 characters.";
    } else if (isDecimal(key)) {
      const price = key === "inputPrice" || key === "outputPrice";
      const zeroAllowed = price || key === "sales";
      const value = /^(?:\d+(?:\.\d{0,6})?|\.\d{1,6})$/.test(text) ? rate(text) : null;
      if (value !== null && (zeroAllowed || value > 0n)) {
        if (!price || value <= 10_000_000_000n) return value;
        errors[key] = "The maximum hosted price is $10,000 per million.";
      } else {
        errors[key] = zeroAllowed ? "Enter zero or more with up to six decimal places."
          : "Use a positive rate with up to six decimal places.";
      }
    } else if (key === "utilization") {
      if (/^\d+$/.test(text) && BigInt(text) > 0n && BigInt(text) <= 100n) return BigInt(text);
      errors[key] = "Enter a whole percentage from 1 to 100.";
    } else {
      const count = /^\d+$/.test(text) ? BigInt(text) : null;
      if (count === null || (key !== "reserve" && !count)) {
        errors[key] = key === "reserve" ? "Enter zero or more whole hosts." : "Enter a positive whole number.";
      } else if (key === "inputTokens" && count > 10_000_000n) {
        errors[key] = "Hosted chat allows up to 10,000,000 input tokens.";
      } else if (key === "outputTokens" && count > 1_000_000n) {
        errors[key] = "Hosted chat allows up to 1,000,000 output tokens.";
      } else return count;
    }
    return null;
  }
  return { read, errors };
}

export function estimate(values: typeof empty) {
  const { read, errors } = parser(values);
  const hosts = read("hosts"), devices = read("devices"), width = read("width"), reserve = read("reserve");
  const speed = read("rate"), utilization = read("utilization"), demand = read("demand"), gateway = read("gateway");
  if (hosts && reserve !== null && reserve >= hosts) errors.reserve = "Leave at least one host in service.";
  if (devices && width && width > devices) errors.width = "Each copy must fit on a single host.";
  if (!hosts || !devices || !width || reserve === null || errors.reserve || errors.width) return { errors };

  const serving = hosts - reserve;
  const replicas = serving * (devices / width);
  const layout = {
    replicas, total: hosts * devices, usable: replicas * width,
    reserved: reserve * devices, stranded: serving * (devices % width),
  };
  if (!speed || !utilization || errors.gateway) return { errors, layout };
  const model = replicas * speed;
  const limit = gateway && gateway < model ? gateway : model;
  const throughput = limit * utilization; // millionths times a whole percentage
  const users = demand ? throughput * 60n / (100n * demand) : null;
  return { errors, layout, result: { model, gateway, throughput, users } };
}

function usd(amount: bigint, scale: bigint, places = 2) {
  const units = 10n ** BigInt(places);
  const absolute = amount < 0n ? -amount : amount;
  const rounded = (absolute * units + scale / 2n) / scale;
  if (!rounded && absolute) return `${amount < 0n ? "Loss under" : "Under"} $0.${"1".padStart(places, "0")}`;
  const dollars = format(rounded / units);
  return `${amount < 0n ? "−" : ""}$${dollars}.${String(rounded % units).padStart(places, "0")}`;
}

export function projectSales(values: typeof empty, total?: bigint, throughput?: bigint) {
  const { read, errors } = parser(values);
  const gpuCost = read("gpuCost"), sales = read("sales");
  const input = read("inputTokens"), output = read("outputTokens");
  const inputPrice = read("inputPrice"), outputPrice = read("outputPrice");
  if (!throughput || !total || !gpuCost || sales === null || !input || !output ||
      inputPrice === null || outputPrice === null) return { errors };

  // Match the hosted chat ledger. Round up once per complete request to a microdollar.
  const million = 1_000_000n;
  const charge = (input * inputPrice + output * outputPrice + million - 1n) / million;
  // Preserve the peak estimate's eight decimal places through the daily projection.
  const rateScale = million * 100n;
  const requested = sales * 100n;
  const sold = requested > throughput ? throughput : requested;
  const gpuHours = total * 24n;
  const cost = gpuHours * gpuCost * rateScale;
  const revenue = sold * 86400n * charge;
  const maximum = throughput * 86400n * charge;
  const tokens = sold * 86400n * (input + output);
  const dollarScale = million * rateScale;

  return { errors, daily: {
    gpuHours: format(gpuHours),
    sold: format(sold, 8),
    capped: requested > throughput,
    cost: usd(cost, dollarScale),
    revenue: usd(revenue, dollarScale),
    balance: usd(revenue - cost, dollarScale),
    costPerMillion: tokens ? usd(cost, tokens, 4) : null,
    // Round the minimum share up so the displayed threshold covers costs.
    breakEven: maximum >= cost ? format((cost * 10_000n + maximum - 1n) / maximum, 2) + "%" : null,
  } };
}
