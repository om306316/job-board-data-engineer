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

export function openingDate(job: DatedOpening) {
  const posted = officialDate(job.posted);
  return posted !== undefined
    ? { timestamp: posted, label: "Posted" }
    : { timestamp: officialDate(job.firstDiscovered) ?? officialDate(job.foundOn), label: "Discovered" };
}

export function newestFirst(a: DatedOpening, b: DatedOpening) {
  return (openingDate(b).timestamp ?? 0) - (openingDate(a).timestamp ?? 0)
    || a.company.localeCompare(b.company) || a.jobId.localeCompare(b.jobId);
}
