import { indiaDay, officialDate, postedDay, postedStatus } from "./dates";

export { indiaDay };
export type JobFilters = { company: string; location: string; postedDays: number };
type FilterableJob = { company: string; location: string; posted?: string };
export const emptyFilters = (): JobFilters => ({ company: "", location: "", postedDays: 0 });

// Smallest stated years-of-experience figure, or undefined when no years are stated.
export function minimumYears(experience?: string): number | undefined {
  const years = [...(experience ?? "").matchAll(/(\d{1,2})(?:\s*(?:\+|-|–|to)\s*\d{1,2})?\s*\+?\s*(?:years?|yrs?)\b/gi)].map(match => Number(match[1]));
  return years.length ? Math.min(...years) : undefined;
}
export const experienceText = (experience?: string): string =>
  !experience?.trim() || /^unavailable$/i.test(experience.trim()) ? "Experience unavailable" : experience.trim();

export type Fit = "strong" | "stretch" | "aligned";
// Four years is a stretch even if a record claims a strong fit; the backend also reports stretch only in fitReasons. Unknown values are never strong.
export function fitOf(job: { fit?: string; experience?: string; fitReasons?: string[] }): Fit {
  if (job.fit === "stretch" || job.fitReasons?.some(reason => /^stretch\b/i.test(reason))) return "stretch";
  const years = minimumYears(job.experience);
  const fourOrMore = years !== undefined && years >= 4;
  if (job.fit !== "strong") return fourOrMore ? "stretch" : "aligned";
  return fourOrMore ? "stretch" : "strong";
}

export function jobLocations(value: string): string[] {
  return [...new Set(value.split(/[;\n]+/).map(location => location.trim()).filter(Boolean))];
}

export function matchesJobFilters(job: FilterableJob, filters: JobFilters, day: string): boolean {
  if (filters.company && job.company !== filters.company) return false;
  if (filters.location && !jobLocations(job.location).includes(filters.location)) return false;
  if (!filters.postedDays) return true;
  // Only a valid, non-future official posting date can satisfy a time filter; discovery dates never substitute.
  const posted = postedDay(job.posted), end = officialDate(day);
  return postedStatus(job.posted, day) === "valid" && posted !== undefined && end !== undefined
    && posted >= end - (filters.postedDays - 1) * 86_400_000;
}
