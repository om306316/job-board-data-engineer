import { officialDate } from "./dates";

export type JobFilters = { company: string; location: string; postedDays: number };
type FilterableJob = { company: string; location: string; posted?: string };
export const emptyFilters = (): JobFilters => ({ company: "", location: "", postedDays: 0 });
export const currentOpeningTitle = (title: string): boolean => !/\bdata[\s-]*engineer(?:s|ing)?\b/i.test(title);

export function indiaDay(timestamp: number = Date.now()): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Kolkata", year: "numeric", month: "2-digit", day: "2-digit",
  }).format(timestamp);
}

export function jobLocations(value: string): string[] {
  return [...new Set(value.split(/[;\n]+/).map(location => location.trim()).filter(Boolean))];
}

export function matchesJobFilters(job: FilterableJob, filters: JobFilters, day: string): boolean {
  if (filters.company && job.company !== filters.company) return false;
  if (filters.location && !jobLocations(job.location).includes(filters.location)) return false;
  if (!filters.postedDays) return true;
  const timestamp = officialDate(job.posted);
  const posted = timestamp === undefined ? undefined : officialDate(indiaDay(timestamp));
  const end = officialDate(day);
  return posted !== undefined && end !== undefined
    && posted >= end - (filters.postedDays - 1) * 86_400_000 && posted <= end;
}
