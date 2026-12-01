import { indiaDay, officialDate, postedDay, postedStatus } from "./dates";

export { indiaDay };
export type JobFilters = { company: string; location: string; postedDays: number };
type FilterableJob = { company: string; location: string; posted?: string };
export const emptyFilters = (): JobFilters => ({ company: "", location: "", postedDays: 0 });

export const experienceText = (experience?: string): string =>
  !experience?.trim() || /^unavailable$/i.test(experience.trim()) ? "Experience unavailable" : experience.trim();

export type Fit = "strong" | "stretch" | "aligned" | "unconfirmed";
export function fitOf(job: { tier?: string; fit?: string; minimumExperience?: number | null; fitReasons?: string[] }): Fit {
  const years = job.minimumExperience;
  if ((job.tier && job.tier !== "confirmed") || !["strong", "stretch", "aligned"].includes(job.fit ?? "")
      || (years != null && (years < 1 || years > 4))) return "unconfirmed";
  if (years === 4 || job.fit === "stretch" || job.fitReasons?.some(reason => /^stretch\b/i.test(reason))) return "stretch";
  return job.fit === "strong" && years !== null ? "strong" : "aligned";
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
