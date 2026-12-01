import { test, expect } from "@playwright/test";
import { newestFirst, officialDate, openingDate } from "../src/dates";
import { currentOpeningTitle, emptyFilters, jobLocations, matchesJobFilters } from "../src/filters";

test("current openings exclude data-engineering titles but not software data-platform roles", () => {
  for (const title of ["Data Engineer", "Senior Data Engineer", "Data-Engineer II", "Software Engineer, Data Engineering"]) {
    expect(currentOpeningTitle(title)).toBe(false);
  }
  expect(currentOpeningTitle("Software Engineer II, Data Platform")).toBe(true);
});

test("official dates normalize without accepting relative, ambiguous or invalid dates", () => {
  expect(officialDate("November  4, 2026")).toBe(Date.UTC(2026, 10, 4));
  expect(officialDate("Nov 4, 2026")).toBe(Date.UTC(2026, 10, 4));
  expect(officialDate("2026-11-04T10:30:00Z")).toBe(Date.UTC(2026, 10, 4, 10, 30));
  for (const value of ["Unavailable", "30+ days ago", "11/04/2026", "2026-02-30", "2026-13-01"]) expect(officialDate(value)).toBeUndefined();
});

test("posting date wins over discovery, and missing posting dates use an honestly labelled fallback", () => {
  const base = { company: "Example", jobId: "one", foundOn: "2026-11-30", firstDiscovered: "2026-11-30T12:00:00Z" };
  expect(openingDate({ ...base, posted: "2026-11-01" })).toEqual({ timestamp: Date.UTC(2026, 10, 1), label: "Posted" });
  expect(openingDate({ ...base, posted: "Unavailable" })).toEqual({ timestamp: Date.UTC(2026, 10, 30, 12), label: "Discovered" });
  const rows = [
    { ...base, jobId: "old", posted: "2026-11-01" },
    { ...base, jobId: "fallback", posted: "Unavailable" },
    { ...base, jobId: "recent", posted: "2026-11-29" },
  ];
  expect(rows.sort(newestFirst).map(j => j.jobId)).toEqual(["fallback", "recent", "old"]);
});

test("posted presets use inclusive India calendar days and never substitute discovery dates", () => {
  const job = { company: "Example", location: "India", foundOn: "2026-12-01", firstDiscovered: "2026-12-01T01:30:00Z" };
  const filters = { ...emptyFilters(), postedDays: 1 };
  const matches = (posted: string, days = 1) => matchesJobFilters(
    { ...job, posted }, { ...filters, postedDays: days }, "2026-12-01");
  expect(matches("2026-11-30T18:29:59.999Z")).toBe(false);
  expect(matches("2026-11-30T18:30:00Z")).toBe(true);
  expect(matches("2026-12-01T18:29:59.999Z")).toBe(true);
  expect(matches("2026-12-01T18:30:00Z")).toBe(false);
  expect(matches("2026-11-24T18:30:00Z", 7)).toBe(true);
  expect(matches("2026-11-24T18:29:59.999Z", 7)).toBe(false);
  expect(matches("2026-11-02", 30)).toBe(true);
  expect(matches("2026-11-01", 30)).toBe(false);
  expect(matchesJobFilters(job, filters, "2026-12-01")).toBe(false);
  expect(matches("Unavailable")).toBe(false);
  expect(matches("3 days ago")).toBe(false);
  expect(matchesJobFilters(job, emptyFilters(), "2026-12-01")).toBe(true);
});

test("company and exact individual locations combine without splitting city-country commas", () => {
  const job = { company: "Example", location: "Bengaluru, India; Hyderabad, India; Bengaluru, India", posted: "2026-12-01" };
  expect(jobLocations(job.location)).toEqual(["Bengaluru, India", "Hyderabad, India"]);
  const filters = { company: "Example", location: "Hyderabad, India", postedDays: 7 };
  expect(matchesJobFilters(job, filters, "2026-12-01")).toBe(true);
  expect(matchesJobFilters(job, { ...filters, company: "Other" }, "2026-12-01")).toBe(false);
  expect(matchesJobFilters(job, { ...filters, location: "India" }, "2026-12-01")).toBe(false);
  expect(matchesJobFilters(job, { ...filters, location: "Chennai, India" }, "2026-12-01")).toBe(false);
});
