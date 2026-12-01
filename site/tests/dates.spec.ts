import { test, expect } from "@playwright/test";
import { discoveredDay, indiaDay, newestFirst, officialDate, openingDate, postedStatus } from "../src/dates";
import { emptyFilters, experienceText, fitOf, jobLocations, matchesJobFilters, minimumYears } from "../src/filters";

test("fit relies on the backend, never on title keywords, and a four-year minimum is a stretch", () => {
  expect(fitOf({ fit: "strong", experience: "2-4 years" })).toBe("strong");
  expect(fitOf({ fit: "strong", experience: "3+ years of experience" })).toBe("strong");
  expect(fitOf({ fit: "strong", experience: "Unavailable" })).toBe("strong");
  expect(fitOf({ fit: "strong", experience: "4+ years" })).toBe("stretch");
  expect(fitOf({ fit: "strong", experience: "4-6 years of Spark" })).toBe("stretch");
  expect(fitOf({ fit: "stretch", experience: "3 years" })).toBe("stretch");
  expect(fitOf({ fit: "aligned", experience: "1 year" })).toBe("aligned");
  expect(fitOf({ fit: "aligned", experience: "4 years" })).toBe("stretch");
  expect(fitOf({ fit: "aligned", experience: "Unavailable", fitReasons: ["Stretch: 4 years required versus approximately 3 stated"] })).toBe("stretch");
  expect(fitOf({ fit: "aligned", experience: "2 years", fitReasons: ["Posting mentions Python"] })).toBe("aligned");
  expect(fitOf({ fit: "unexpected", experience: "1 year" })).toBe("aligned");
  expect(fitOf({})).toBe("aligned");
});

test("years of experience are parsed conservatively and absent years display as unavailable", () => {
  expect(minimumYears("1-4 years")).toBe(1);
  expect(minimumYears("Minimum 4 yrs")).toBe(4);
  expect(minimumYears("Senior level")).toBeUndefined();
  expect(minimumYears("Unavailable")).toBeUndefined();
  for (const value of [undefined, "", "  ", "Unavailable"]) expect(experienceText(value)).toBe("Experience unavailable");
  expect(experienceText(" 2-4 years ")).toBe("2-4 years");
});

test("official dates normalize without accepting relative, ambiguous or invalid dates", () => {
  expect(officialDate("November  4, 2026")).toBe(Date.UTC(2026, 10, 4));
  expect(officialDate("Nov 4, 2026")).toBe(Date.UTC(2026, 10, 4));
  expect(officialDate("2026-11-04T10:30:00Z")).toBe(Date.UTC(2026, 10, 4, 10, 30));
  for (const value of ["Unavailable", "30+ days ago", "11/04/2026", "2026-02-30", "2026-13-01"]) expect(officialDate(value)).toBeUndefined();
});

test("posting date wins over discovery, and missing or future posting dates use an honestly labelled fallback", () => {
  const base = { company: "Example", jobId: "one", foundOn: "2026-11-30", firstDiscovered: "2026-11-30T12:00:00Z" };
  const day = "2026-11-30";
  expect(openingDate({ ...base, posted: "2026-11-01" }, day)).toEqual({ timestamp: Date.UTC(2026, 10, 1), label: "Posted" });
  expect(openingDate({ ...base, posted: "Unavailable" }, day)).toEqual({ timestamp: Date.UTC(2026, 10, 30, 12), label: "Discovered" });
  expect(openingDate({ ...base, posted: "2026-12-01" }, day)).toEqual({ timestamp: Date.UTC(2026, 10, 30, 12), label: "Discovered" });
  expect(openingDate({ ...base, posted: "2026-11-30" }, day).label).toBe("Posted");
  expect(postedStatus("2026-12-01", day)).toBe("future");
  expect(postedStatus("2026-11-30T18:30:00Z", day)).toBe("future");
  expect(postedStatus("2026-11-30T18:29:59Z", day)).toBe("valid");
  expect(postedStatus("30+ days ago", day)).toBe("unavailable");
  const rows = [
    { ...base, jobId: "old", posted: "2026-11-01" },
    { ...base, jobId: "fallback", posted: "Unavailable" },
    { ...base, jobId: "future", posted: "2099-01-01" },
    { ...base, jobId: "recent", posted: "2026-11-29" },
  ];
  expect(rows.sort(newestFirst(day)).map(j => j.jobId)).toEqual(["fallback", "future", "recent", "old"]);
});

test("new means first discovered on the India calendar day, whatever the posting date", () => {
  expect(discoveredDay({ foundOn: "2026-12-01", firstDiscovered: "2026-11-30T18:30:00Z" })).toBe("2026-12-01");
  expect(discoveredDay({ foundOn: "2026-12-01", firstDiscovered: "2026-11-30T18:29:59Z" })).toBe("2026-11-30");
  expect(discoveredDay({ foundOn: "2026-12-01" })).toBe("2026-12-01");
  expect(discoveredDay({ foundOn: "soon", firstDiscovered: "yesterday" })).toBeUndefined();
  expect(indiaDay(Date.UTC(2026, 11, 1, 18, 30))).toBe("2026-12-02");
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
  expect(matches("2026-12-05", 30)).toBe(false);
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
