type DatedOpening = { posted?: string; firstDiscovered?: string; foundOn: string; company: string; jobId: string };
const months = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];

export function officialDate(value?: string): number | undefined {
  if (!value) return undefined;
  const iso = /^(\d{4})-(\d{2})-(\d{2})(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2}))?$/.exec(value);
  const written = /^([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})$/.exec(value.trim());
  if (!iso && !written) return undefined;
  const year = Number(iso?.[1] ?? written?.[3]);
  const month = iso ? Number(iso[2]) - 1 : months.findIndex(m => m === written![1].toLowerCase() || m.slice(0, 3) === written![1].toLowerCase());
  const day = Number(iso?.[3] ?? written?.[2]);
  const calendar = new Date(Date.UTC(year, month, day));
  if (month < 0 || calendar.getUTCFullYear() !== year || calendar.getUTCMonth() !== month || calendar.getUTCDate() !== day) return undefined;
  const timestamp = iso && value.includes("T") ? Date.parse(value) : calendar.getTime();
  return Number.isFinite(timestamp) ? timestamp : undefined;
}

export function indiaDay(timestamp: number = Date.now()): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit",
  }).format(timestamp);
}

// The India calendar day of an official date, as UTC midnight so days compare by simple arithmetic.
export function postedDay(value?: string): number | undefined {
  const timestamp = officialDate(value);
  return timestamp === undefined ? undefined : officialDate(indiaDay(timestamp));
}

export type PostedStatus = "valid" | "future" | "unavailable";

// A future official date is invalid evidence: it is never shown, sorted or filtered as "Posted".
export function postedStatus(value: string | undefined, day: string): PostedStatus {
  const posted = postedDay(value), end = officialDate(day);
  if (posted === undefined || end === undefined) return "unavailable";
  return posted > end ? "future" : "valid";
}

// First-discovered India calendar day, preferring the exact timestamp over the stored day.
export function discoveredDay(job: Pick<DatedOpening, "firstDiscovered" | "foundOn">): string | undefined {
  const timestamp = officialDate(job.firstDiscovered);
  if (timestamp !== undefined) return indiaDay(timestamp);
  return officialDate(job.foundOn) === undefined ? undefined : job.foundOn;
}

export function openingDate(job: DatedOpening, day: string = indiaDay()) {
  if (postedStatus(job.posted, day) === "valid") return { timestamp: officialDate(job.posted), label: "Posted" };
  return { timestamp: officialDate(job.firstDiscovered) ?? officialDate(job.foundOn), label: "Discovered" };
}

export const newestFirst = (day: string) => (a: DatedOpening, b: DatedOpening) =>
  (openingDate(b, day).timestamp ?? 0) - (openingDate(a, day).timestamp ?? 0)
    || a.company.localeCompare(b.company) || a.jobId.localeCompare(b.jobId);
