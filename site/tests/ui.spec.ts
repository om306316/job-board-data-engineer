import { test, expect, type Route } from "@playwright/test";
import { readFileSync, mkdirSync, existsSync } from "node:fs";
import path from "node:path";
import { currentOpeningTitle } from "../src/filters";
const project = "demo-data-engineer-job-radar";
const base = `http://127.0.0.1:8080/v1/projects/${project}/databases/(default)/documents`;
const encode = (v: any): any => v === null ? {nullValue:null} : v instanceof Date ? {timestampValue:v.toISOString()} : typeof v === "boolean" ? {booleanValue:v} :
  typeof v === "number" ? {integerValue:String(v)} : Array.isArray(v) ? {arrayValue:{values:v.map(encode)}} : {stringValue:String(v)};
async function put(collection: string, id: string, data: Record<string,unknown>) {
  const r = await fetch(`${base}/${collection}/${id}`, {method:"PATCH", headers:{"Content-Type":"application/json",Authorization:"Bearer owner"},
    body:JSON.stringify({fields:Object.fromEntries(Object.entries(data).map(([k,v])=>[k,encode(v)]))})});
  if (!r.ok) throw new Error(await r.text());
}
async function application(id: string) {
  const response = await fetch(`${base}/applications/${id}`,{headers:{Authorization:"Bearer owner"}});
  if (!response.ok) throw new Error(await response.text());
  return (await response.json()).fields;
}
test("open-only loading preserves closed direct/referral history and same-ID reopening", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const fixture = {
    company:"Synthetic fixture",title:"Synthetic software engineer",location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",foundOn:"2026-12-01",baseline:true,fit:"aligned",fitReasons:[],fitScore:40,
    skills:[],description:"Synthetic query fixture, not a real opening.",
  };
  for (const [id,closed] of [["open",false],["closed-applied",true],["closed-unused",true]] as const) {
    await put("trackerJobs",id,{...fixture,jobId:id,closed});
  }
  await put("applications","closed-applied",{
    applied:true,method:"both",appliedAt:new Date("2025-01-01T00:00:00Z"),
    rejectionReceived:true,rejectedAt:new Date("2025-01-02T00:00:00Z"),
  });
  const original = await application("closed-applied");
  await put("trackerMeta","status",{syncSchema:1,lastRefreshed:"2026-12-01T02:00:00Z",complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator('[data-job-id="open"]')).toBeVisible();
  await expect(page.locator(".job-row")).toHaveCount(1);
  for (const name of [/^Applied 1/,/^Referral applied 1/]) {
    await page.getByRole("button",{name}).click();
    await expect(page.locator(".job-row")).toHaveCount(1);
    await expect(page.locator('[data-job-id="closed-applied"] .closed')).toHaveText("Closed");
  }
  await put("trackerJobs","closed-applied",{...fixture,jobId:"closed-applied",closed:false});
  await expect(page.locator('[data-job-id="closed-applied"] .closed')).toHaveCount(0);
  await expect(page.locator(".job-row")).toHaveCount(1);
  expect(await application("closed-applied")).toEqual(original);
  await page.reload();
  await page.getByRole("button",{name:/^Applied 1/}).click();
  await expect(page.locator('[data-job-id="closed-applied"]')).toBeVisible();
  await put("trackerJobs","closed-applied",{...fixture,jobId:"closed-applied",closed:true});
  await expect(page.locator('[data-job-id="closed-applied"] .closed')).toHaveText("Closed");
  expect(await application("closed-applied")).toEqual(original);
});
test("Opening closed now persists across refreshes without deleting jobs or application history", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const fixture = {
    company:"Synthetic dismissal fixture",title:"Software Engineer",location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",foundOn:"2026-12-01",baseline:true,fit:"strong",fitReasons:[],fitScore:50,
    skills:[],closed:false,description:"Synthetic dismissal fixture, not a real opening.",
  };
  for (const id of ["old-id","new-id","direct","referral","both"]) {
    await put("trackerJobs",id,{...fixture,jobId:id});
  }
  const history: Record<string,unknown> = {};
  for (const method of ["direct","referral","both"]) {
    await put("applications",method,{
      applied:true,method,appliedAt:new Date("2025-01-01T00:00:00Z"),
      rejectionReceived:true,rejectedAt:new Date("2025-01-02T00:00:00Z"),
    });

    await put("openingDismissals",method,{dismissedAt:new Date("2025-01-03T00:00:00Z")});
    history[method] = await application(method);
  }
  const metadata = {syncSchema:1,lastRefreshed:"2026-12-01T02:00:00Z",complete:1,companies:1};
  await put("trackerMeta","status",metadata);
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator(".job-row")).toHaveCount(2);
  const old = page.locator('[data-job-id="old-id"]');
  await old.getByRole("button",{name:"Opening closed now",exact:true}).click();
  await expect(old).toHaveCount(0);
  await expect(page.locator('[data-job-id="new-id"]')).toBeVisible();
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(old).toBeVisible();
  await expect(page.getByText("Opening restored to your list.")).toBeVisible();
  await old.getByRole("button",{name:"Opening closed now",exact:true}).click();
  await expect(old).toHaveCount(0);
  await expect(page.getByText("Removed from your openings, not from tracker history.")).toBeVisible();
  const dismissed = await (await fetch(`${base}/openingDismissals/old-id`,{headers:{Authorization:"Bearer owner"}})).json();
  expect(dismissed.fields.dismissedAt.timestampValue).toBeTruthy();
  const retained = await (await fetch(`${base}/trackerJobs/old-id`,{headers:{Authorization:"Bearer owner"}})).json();
  expect(retained.fields.closed.booleanValue).toBe(false);
  expect((await fetch(`${base}/applications/old-id`,{headers:{Authorization:"Bearer owner"}})).status).toBe(404);
  await page.reload();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(old).toHaveCount(0);
  await put("trackerJobs","old-id",{...fixture,jobId:"old-id",title:"Refreshed Software Engineer"});
  await put("trackerMeta","status",{...metadata,lastRefreshed:"2026-12-01T04:00:00Z"});
  await page.reload();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.locator('[data-job-id="new-id"]')).toBeVisible();
  await expect(old).toHaveCount(0);
  for (const name of [/^Applied 2/,/^Referral applied 2/]) {
    await page.getByRole("button",{name}).click();
    await expect(page.locator(".job-row")).toHaveCount(2);
    await expect(page.locator('[data-job-id="both"]')).toBeVisible();
    await expect(page.getByRole("button",{name:"Opening closed now",exact:true})).toHaveCount(0);
  }
  for (const method of ["direct","referral","both"]) expect(await application(method)).toEqual(history[method]);
});
test("Data Engineer titles disappear from openings while prior application history remains", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const fixture = {
    company:"Synthetic title-scope fixture",location:"India",applyUrl:"https://example.com/fixture",
    experience:"3 years",arrangement:"Unavailable",posted:"Unavailable",foundOn:"2026-12-01",
    baseline:true,fit:"aligned",fitReasons:[],fitScore:40,skills:[],closed:false,
    description:"Synthetic title-scope fixture, not a real opening.",
  };
  for (const [id,title] of [
    ["data","Data Engineer II"],["data-history","Senior Data Engineer"],
    ["software","Software Engineer II, Data Platform"],
  ]) await put("trackerJobs",id,{...fixture,jobId:id,title});
  await put("applications","data-history",{
    applied:true,method:"both",appliedAt:new Date("2025-01-01T00:00:00Z"),
    rejectionReceived:false,rejectedAt:null,
  });
  const original = await application("data-history");
  await put("trackerMeta","status",{syncSchema:1,lastRefreshed:"2026-12-01T02:00:00Z",complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.locator('[data-job-id="software"]')).toBeVisible();
  await page.reload();
  await expect(page.locator('[data-job-id="data"]')).toHaveCount(0);
  for (const name of [/^Applied 1/,/^Referral applied 1/]) {
    await page.getByRole("button",{name}).click();
    await expect(page.locator('[data-job-id="data-history"]')).toBeVisible();
  }
  expect(await application("data-history")).toEqual(original);
});
test("Job Radar shares its visible mark with the browser favicon in both themes", async ({page}) => {
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/");
  await expect(page).toHaveTitle("Job Radar · Your next move");
  await expect(page.getByRole("link",{name:/Job Radar/})).toBeVisible();
  await expect(page.getByText("Job Radar brings it all into focus.")).toBeVisible();
  const icon = page.locator('link[rel="icon"]');
  await expect(icon).toHaveAttribute("type","image/svg+xml");
  await expect(icon).toHaveAttribute("href","/job-radar.svg");
  const mark = page.locator(".brand-mark");
  await expect(mark).toHaveAttribute("src",await icon.getAttribute("href") as string);
  expect(await mark.evaluate(image => (image as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  const asset = await page.request.get("/job-radar.svg");
  expect(asset.ok()).toBe(true);
  expect(asset.headers()["content-type"]).toContain("image/svg+xml");
  expect(await asset.text()).toContain("<title>Job Radar</title>");
  await page.getByRole("button",{name:"Toggle color theme"}).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme","light");
  await expect(mark).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  await expect(page.getByRole("link",{name:/Job Radar/})).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390);
});
test("legacy direct, referral and Both share one record and preserve history through method changes", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  for (const id of ["legacy","direct","referral","both"]) await put("trackerJobs",id,{
    jobId:id,company:"Synthetic fixture",title:`Synthetic ${id} engineer`,location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",foundOn:"2026-12-01",baseline:true,fit:"strong",fitReasons:[],fitScore:50,
    skills:["C#"],closed:false,description:"Synthetic method fixture, not a real opening.",
  });
  await put("applications","legacy",{
    applied:true,appliedAt:new Date("2025-01-01T00:00:00Z"),
    rejectionReceived:true,rejectedAt:new Date("2025-01-02T00:00:00Z"),
  });
  const original = await application("legacy");
  await put("trackerMeta","status",{lastRefreshed:"2026-12-01T02:00:00Z",complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator(".job-row")).toHaveCount(3);
  for (const [id,method] of [["direct","applied"],["referral","referral"],["both","both"]]) {
    const row = page.locator(`[data-job-id="${id}"]`);
    await expect(row.getByRole("link",{name:"Apply on official site ↗"})).toHaveAttribute("href","https://example.com/fixture");
    await expect(row.getByRole("link",{name:"Apply on official site ↗"})).toHaveAttribute("target","_blank");
    await page.getByLabel(`Application status for ${id}`).selectOption(method);
    await expect(row).toHaveCount(0);
    const saved = await application(id);
    expect(saved.method.stringValue).toBe(method === "applied" ? "direct" : method);
    expect(saved.appliedAt.timestampValue).toBeTruthy();
  }
  await expect(page.locator(".stats strong").last()).toHaveText(/^4/);
  const directTab = page.getByRole("button",{name:/^Applied \d/});
  const referralTab = page.getByRole("button",{name:/^Referral applied \d/});
  await directTab.click();
  await expect(page.locator(".job-row")).toHaveCount(3);
  await expect(page.locator('[data-job-id="both"]')).toHaveCount(1);
  await expect(page.locator('[data-job-id="legacy"]')).toHaveClass(/rejected/);
  await expect(page.getByLabel("Application status for legacy")).toHaveValue("applied");
  await page.getByLabel("Application status for legacy").focus();
  await expect(page.getByLabel("Application status for legacy")).toBeFocused();
  await page.getByLabel("Application status for legacy").selectOption("both");
  await expect(referralTab).toHaveText("Referral applied 3");
  expect(await application("legacy")).toEqual({...original,method:{stringValue:"both"}});
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(page.getByLabel("Application status for legacy")).toHaveValue("applied");
  expect(await application("legacy")).toEqual({...original,method:{stringValue:"direct"}});
  await page.getByLabel("Application status for legacy").selectOption("both");
  await referralTab.click();
  await expect(page.locator(".job-row")).toHaveCount(3);
  await expect(page.locator('[data-job-id="both"]')).toHaveCount(1);
  await expect(page.locator('[data-job-id="direct"]')).toHaveCount(0);
  await expect(page.locator('[data-job-id="legacy"]')).toHaveClass(/rejected/);
  await page.getByLabel("Application status for legacy").selectOption("referral");
  await expect(directTab).toHaveText("Applied 2");
  expect(await application("legacy")).toEqual({...original,method:{stringValue:"referral"}});
  await page.reload();
  await referralTab.click();
  await expect(page.getByLabel("Application status for legacy")).toHaveValue("referral");
  await page.getByLabel("Application status for legacy").selectOption("both");
  const legacy = page.locator('[data-job-id="legacy"]');
  await legacy.getByRole("button",{name:/Rejection received/}).click();
  await expect(legacy).not.toHaveClass(/rejected/);
  // Method undo must not restore an outcome changed independently afterward.
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(page.getByLabel("Application status for legacy")).toHaveValue("referral");
  expect((await application("legacy")).rejectionReceived.booleanValue).toBe(false);
  expect((await application("legacy")).appliedAt).toEqual(original.appliedAt);
  await page.getByLabel("Application status for legacy").selectOption("both");
  await expect(page.getByLabel("Application status for legacy")).toBeEnabled();
  await expect.poll(async () => (await application("legacy")).method).toEqual({stringValue:"both"});
  const saved = await application("legacy");
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390);
  await expect(referralTab).toBeVisible();
  const toastBounds = await page.locator(".toast").boundingBox();
  expect(toastBounds!.x).toBeGreaterThanOrEqual(16);
  expect(toastBounds!.x + toastBounds!.width).toBeLessThanOrEqual(374);
  await page.getByRole("button",{name:"Dismiss notification"}).click();
  const screenshots = path.resolve("..",".tracker","screenshots");
  mkdirSync(screenshots,{recursive:true});
  await page.screenshot({path:path.join(screenshots,"referral-methods-mobile.png"),animations:"disabled",fullPage:true});
  await page.setViewportSize({width:1440,height:1100});
  await page.screenshot({path:path.join(screenshots,"referral-methods-desktop.png"),animations:"disabled",fullPage:true});
  await page.getByLabel("Application status for legacy").selectOption("not-applied");
  await expect(legacy).toHaveCount(0);
  expect(await application("legacy")).toEqual({
    applied:{booleanValue:false},appliedAt:{nullValue:null},rejectionReceived:{booleanValue:false},rejectedAt:{nullValue:null},
  });
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(page.getByLabel("Application status for legacy")).toHaveValue("both");
  expect((await application("legacy")).method).toEqual(saved.method);
  const all = await (await fetch(`${base}/applications`,{headers:{Authorization:"Bearer owner"}})).json();
  expect(all.documents).toHaveLength(4);
});
test("owner flows, live sections, persistence, mobile and reduced motion", async ({page}) => {
  page.on("pageerror", error => console.error("Browser error:", error.message));
  page.on("console", message => { if (message.type() === "error") console.error(message.text()); });
  const seedPath = path.resolve("..",".tracker","site-seed.json");
  const day = new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
  const fixture = (baseline: boolean, fit: string, jobId: string) => ({
    baseline, fit, jobId, foundOn:day, company:"Example test fixture", title:"Software Engineer",
    applyUrl:"https://example.com/test-fixture", location:"India", experience:"3 years",
    posted:"Unavailable", arrangement:"Unavailable", description:"Synthetic UI-test fixture, not a real opening.",
    fitReasons:["Test fixture"], fitScore:50,skills:["C#"],closed:false,
  });

  const seed = existsSync(seedPath) ? JSON.parse(readFileSync(seedPath,"utf8")) : {
    today:day, jobs:{new:fixture(false,"strong","new"),old:fixture(true,"strong","old"),aligned:fixture(true,"aligned","aligned")},
    meta:{lastRefreshed:new Date().toISOString(),complete:22,companies:44,limitations:["Test fixture"]},
  };
  // The new-today scenario must not expire with a previously exported test fixture.
  for (const job of Object.values(seed.jobs) as {foundOn:string}[]) {
    if (job.foundOn === seed.today) job.foundOn = day;
  }
  seed.today = day;
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  for (const [id, job] of Object.entries(seed.jobs)) await put("trackerJobs",id,job as Record<string,unknown>);
  await put("trackerMeta","status",seed.meta);
  const entries = (Object.entries(seed.jobs) as [string, any][])
    .filter(([,job]) => currentOpeningTitle(job.title));
  const newJobs = entries.filter(([,j]) => !j.baseline && j.foundOn === seed.today);
  expect(newJobs.length).toBeGreaterThan(0);
  const [id, job] = newJobs[0];
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.emulateMedia({ colorScheme:"light" });
  await page.goto("/");
  await expect(page.locator("html")).toHaveAttribute("data-theme","dark");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.getByRole("heading",{name:"New openings for today"})).toBeVisible();
  const section = page.locator(".new-section");
  await expect(section.locator(".job-row")).toHaveCount(newJobs.length);
  await expect(page.locator(".job-row")).toHaveCount(entries.length);
  expect(await page.locator("h2").allTextContents()).toEqual(expect.arrayContaining([
    expect.stringContaining("New openings for today"),expect.stringContaining("Strong fits"),expect.stringContaining("Other openings aligning")]));
  await page.getByLabel(`Application status for ${job.jobId}`).selectOption("applied");
  await expect(page.locator(`[data-job-id="${job.jobId}"]`)).toHaveCount(0);
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(page.locator(`[data-job-id="${job.jobId}"]`)).toHaveCount(1);
  await page.getByLabel(`Application status for ${job.jobId}`).selectOption("applied");
  await page.getByRole("button",{name:/^Applied \d/}).click();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.locator(".date-cell")).toContainText("IST");
  await page.getByRole("button",{name:"Mark rejection received"}).click();
  await expect(page.locator(".job-row")).toHaveClass(/rejected/);
  await page.reload();
  await page.getByRole("button",{name:/^Applied \d/}).click();
  await expect(page.locator(".job-row")).toHaveClass(/rejected/);
  const screenshots = path.resolve("..",".tracker","screenshots");
  mkdirSync(screenshots,{recursive:true});
  await expect(page.locator(".stats strong").first()).toHaveText(new RegExp(`^${entries.length-1}`));
  await page.screenshot({path:path.join(screenshots,"applied-desktop.png"), animations:"disabled"});
  await page.getByRole("button",{name:/Rejection received/}).click();
  await expect(page.locator(".job-row")).not.toHaveClass(/rejected/);
  await page.getByLabel(`Application status for ${job.jobId}`).selectOption("not-applied");
  await page.getByRole("button",{name:/^Jobs \d/}).click();
  await page.locator(".toast").getByRole("button",{name:"Dismiss notification"}).click();
  await expect(section.locator(".job-row")).toHaveCount(newJobs.length);
  await expect(page.locator(".stats strong").first()).toHaveText(new RegExp(`^${entries.length}`));
  await page.screenshot({path:path.join(screenshots,"jobs-desktop.png"), animations:"disabled"});
  await page.setViewportSize({width:390,height:844});
  await expect(page.getByRole("heading",{name:"New openings for today"})).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390);
  await page.screenshot({path:path.join(screenshots,"jobs-mobile.png"), animations:"disabled"});
  await page.emulateMedia({reducedMotion:"reduce"});
  await expect(page.locator(".new-indicator")).toHaveCSS("animation-name","none");
  for (const [key, record] of newJobs) await put("trackerJobs",key,{...record,baseline:true});
  await expect(section).toContainText("You're all caught up.");
  await expect(section).toContainText("Last checked:");
  for (const [key, record] of newJobs) await put("trackerJobs",key,record);
  await page.getByRole("button",{name:/Refresh openings/}).click();
  await expect(page.getByText("Waiting for the tracker on your PC")).toBeVisible();
  const request = await (await fetch(`${base}/refreshRequests/current`, {headers:{Authorization:"Bearer owner"}})).json();
  await put("trackerMeta","status",{...seed.meta,refreshState:"failed",lastRequest:request.fields.requestedAt.timestampValue});
  await expect(page.getByText("Refresh failed. Restart the tracker on your PC and try again.")).toBeVisible();
  await expect(page.getByRole("button",{name:/Refresh openings/})).toBeEnabled();
  await put("trackerMeta","status",{...seed.meta,refreshMode:"cloud"});
  await expect(page.getByRole("link",{name:/Run refresh on GitHub/})).toHaveAttribute("href","https://github.com/om306316/job-board-data-engineer/actions/workflows/refresh.yml");
  await expect(page.getByText("Waiting for the tracker on your PC")).toHaveCount(0);
  await page.getByRole("button",{name:"Sign out"}).click();
  await expect(page.getByRole("button",{name:/Continue with Google/})).toBeVisible();
  await page.screenshot({path:path.join(screenshots,"sign-in-mobile.png"), animations:"disabled"});
});

test("loading, denied access and unseeded setup never look like an empty successful search", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  const held: Route[] = [];
  await page.route("http://127.0.0.1:8080/**", route => { held.push(route); });
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.getByLabel("Loading openings")).toBeVisible();
  await expect(page.getByLabel("Your search at a glance")).toHaveCount(0);
  await expect(page.getByText("You're all caught up.")).toHaveCount(0);
  await page.unroute("http://127.0.0.1:8080/**");
  for (const route of held) await route.continue();
  await expect(page.getByRole("alert")).toContainText("private workspace could not be loaded");
  await expect(page.getByLabel("Your search at a glance")).toHaveCount(0);
  await expect(page.getByText("You're all caught up.")).toHaveCount(0);
  await expect(page.getByRole("button",{name:/Refresh openings/})).toBeDisabled();
  await put("privateConfig","owner",{email:"owner@example.com"});
  await page.getByRole("button",{name:"Retry workspace"}).click();
  await expect(page.getByText("Workspace setup is not finished.")).toBeVisible();
  await expect(page.getByLabel("Your search at a glance")).toHaveCount(0);
  await expect(page.getByText("You're all caught up.")).toHaveCount(0);
  await put("trackerMeta","status",{lastRefreshed:new Date().toISOString(),complete:44,companies:44});
  await expect(page.getByLabel("Your search at a glance")).toBeVisible();
  await expect(page.getByText("You're all caught up.")).toBeVisible();
});

test("each section is newest first, discovery fallback is labelled, Applied uses application time", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const day = new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
  const rows = [
    {jobId:"new-old",fit:"strong",baseline:false,posted:"2000-01-01"},
    {jobId:"new-recent",fit:"aligned",baseline:false,posted:"2001-01-01"},
    {jobId:"strong-old",fit:"strong",baseline:true,posted:"2000-01-01"},
    {jobId:"strong-fallback",fit:"strong",baseline:true,posted:"Unavailable"},
    {jobId:"aligned-old",fit:"aligned",baseline:true,posted:"2000-01-01"},
    {jobId:"aligned-recent",fit:"aligned",baseline:true,posted:"2001-01-01"},
  ];
  for (const row of rows) await put("trackerJobs",row.jobId,{
    ...row,foundOn:day,firstDiscovered:new Date().toISOString(),company:"Synthetic fixture",title:"Software Engineer",
    applyUrl:"https://example.com/fixture",location:"India",experience:"3 years",arrangement:"Unavailable",
    description:"Synthetic sorting fixture, not a real opening.",fitReasons:[],fitScore:row.fit==="strong"?100:1,skills:[],closed:false,
  });

  await put("trackerMeta","status",{lastRefreshed:new Date().toISOString(),complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  for (const [section, ids] of [
    ["New openings for today",["new-recent","new-old"]],
    ["Strong fits",["strong-fallback","strong-old"]],
    ["Other openings aligning",["aligned-recent","aligned-old"]],
  ] as const) {
    const table = page.getByRole("table",{name:section});
    await expect(table.locator(".job-row")).toHaveCount(2);
    expect(await table.locator(".job-row").evaluateAll(nodes=>nodes.map(n=>n.getAttribute("data-job-id")))).toEqual(ids);
  }
  await expect(page.locator('[data-job-id="strong-fallback"] .date-cell')).toContainText("DISCOVERED");
  await expect(page.locator('[data-job-id="strong-fallback"] .date-cell')).toContainText("Official posting date unavailable");
  await page.getByLabel("Application status for new-recent").selectOption("applied");
  await page.getByLabel("Application status for new-old").selectOption("applied");
  await page.getByRole("button",{name:/^Applied \d/}).click();
  await expect(page.locator(".job-row")).toHaveCount(2);
  expect(await page.locator(".job-row").evaluateAll(nodes=>nodes.map(n=>n.getAttribute("data-job-id")))).toEqual(["new-old","new-recent"]);
});

test("company, individual location and posted filters combine with search and reset on mobile", async ({page}) => {
    await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
    await put("privateConfig","owner",{email:"owner@example.com"});
    await page.clock.setFixedTime(new Date("2026-12-01T02:00:00Z"));
    const rows = [
      {jobId:"new-old",baseline:false,fit:"strong"},
      {jobId:"new-recent",baseline:false,fit:"strong",posted:"2026-12-01T01:00:00Z",skills:["Go"]},
      {jobId:"strong",baseline:true,fit:"strong"},
      {jobId:"aligned",baseline:true,fit:"aligned"},
      {jobId:"before-midnight",baseline:true,fit:"strong",posted:"2026-11-30T18:29:59.999Z"},
      {jobId:"unknown-posted",baseline:true,fit:"strong",posted:"Unavailable"},
      {jobId:"other-company",baseline:true,fit:"strong",company:"Other fixture"},
      {jobId:"other-location",baseline:true,fit:"aligned",location:"Bengaluru, India"},
    ];
    for (const row of rows) await put("trackerJobs",row.jobId,{
      company:"Example fixture",location:"Bengaluru, India; Hyderabad, India",foundOn:"2026-12-01",
      firstDiscovered:"2026-12-01T01:30:00Z",posted:"2026-11-30T18:30:00Z",skills:["C#"],
      title:"Software Engineer",applyUrl:"https://example.com/fixture",experience:"3 years",
      arrangement:"Unavailable",description:"Synthetic filter fixture, not a real opening.",
      fitReasons:[],fitScore:50,closed:false,...row,
    });

    await put("trackerMeta","status",{lastRefreshed:"2026-12-01T02:00:00Z",complete:2,companies:2});
    await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
    await page.goto("/");
    await page.getByRole("button",{name:/Continue with Google/}).click();
    await expect(page.locator(".job-row")).toHaveCount(8);
    const company = page.getByRole("combobox",{name:"Company",exact:true});
    const location = page.getByRole("combobox",{name:"Location",exact:true});
    const posted = page.getByRole("combobox",{name:"Posted",exact:true});
    await expect(company.locator("option")).toHaveText(["All companies","Example fixture","Other fixture"]);
    await expect(location.locator("option")).toHaveText(["All locations","Bengaluru, India","Hyderabad, India"]);
    expect(await page.locator(".new-section .job-row").evaluateAll(nodes=>nodes.map(n=>n.getAttribute("data-job-id")))).toEqual(["new-recent","new-old"]);
    await company.selectOption("Example fixture");
    await location.selectOption("Hyderabad, India");
    await posted.selectOption("1");
    await page.getByRole("textbox",{name:"Search openings"}).fill("C#");
    await expect(page.locator(".job-row")).toHaveCount(3);
    for (const title of ["New openings for today","Strong fits","Other openings aligning"]) {
      await expect(page.getByRole("table",{name:title}).locator(".job-row")).toHaveCount(1);
    }
    await expect(page.getByText("Showing 3 of 8 openings")).toBeVisible();
    await expect(page.locator('[data-job-id="before-midnight"]')).toHaveCount(0);
    await expect(page.locator('[data-job-id="unknown-posted"]')).toHaveCount(0);
    await company.focus();
    await page.keyboard.press("Tab");
    await expect(location).toBeFocused();
    await page.keyboard.press("/");
    await expect(location).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(posted).toBeFocused();
    const screenshots = path.resolve("..",".tracker","screenshots");
    mkdirSync(screenshots,{recursive:true});
    await page.screenshot({path:path.join(screenshots,"filters-desktop.png"),animations:"disabled"});
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390);
    await expect(company).toBeVisible();
    await expect(location).toBeVisible();
    await expect(posted).toBeVisible();
    await page.screenshot({path:path.join(screenshots,"filters-mobile.png"),animations:"disabled"});
    await page.getByRole("button",{name:"Reset filters",exact:true}).click();
    await expect(company).toHaveValue("");
    await expect(location).toHaveValue("");
    await expect(posted).toHaveValue("0");
    await expect(page.getByRole("textbox",{name:"Search openings"})).toHaveValue("");
    await expect(page.locator(".job-row")).toHaveCount(8);
    await expect(page.locator('[data-job-id="unknown-posted"]')).toHaveCount(1);
    await expect(page.getByRole("button",{name:"Reset filters",exact:true})).toBeDisabled();
});

test("approved viewer can search and filter but has no editing or refresh controls", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  await put("privateConfig","viewers",{emails:["viewer@example.com"]});
  await put("trackerJobs","viewer-fixture",{
    jobId:"viewer-fixture",company:"Synthetic fixture",title:"Software Engineer",location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",foundOn:"2026-12-01",baseline:true,fit:"strong",fitReasons:[],fitScore:50,
    skills:["C#"],closed:false,description:"Synthetic viewer fixture, not a real opening.",
  });
  await put("trackerMeta","status",{lastRefreshed:"2026-12-01T02:00:00Z",refreshMode:"cloud",complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.route("http://127.0.0.1:9099/**/accounts:signInWithIdp*", async route => {
    const body = route.request().postDataJSON();
    const parameters = new URLSearchParams(body.postBody);
    parameters.set("id_token", JSON.stringify({sub:"synthetic-viewer",email:"viewer@example.com",email_verified:true}));
    await route.continue({postData:JSON.stringify({...body,postBody:parameters.toString()})});
  });
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.getByText("Read-only workspace access")).toBeVisible();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.getByLabel("Application status for viewer-fixture")).toHaveCount(0);
  await expect(page.getByRole("link",{name:/Run refresh on GitHub/})).toHaveCount(0);
  await expect(page.getByRole("button",{name:/Refresh openings/})).toHaveCount(0);
  await expect(page.getByRole("button",{name:"Opening closed now",exact:true})).toHaveCount(0);
  await page.getByRole("combobox",{name:"Company",exact:true}).selectOption("Synthetic fixture");
  await page.getByRole("textbox",{name:"Search openings"}).fill("C#");
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.locator(".viewer-status")).toHaveText("Not applied");
  await expect(page.getByRole("link",{name:"Apply on official site ↗"})).toBeVisible();
  await put("applications","viewer-fixture",{
    applied:true,method:"both",appliedAt:new Date("2025-01-01T00:00:00Z"),
    rejectionReceived:true,rejectedAt:new Date("2025-01-02T00:00:00Z"),
  });
  await page.getByRole("button",{name:/^Applied \d/}).click();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.locator(".viewer-status")).toHaveText("Both");
  await expect(page.getByLabel("Application status for viewer-fixture")).toHaveCount(0);
  await expect(page.getByRole("button",{name:/rejection received/})).toHaveCount(0);
  await page.getByRole("button",{name:/^Referral applied \d/}).click();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.locator(".viewer-status")).toHaveText("Both");
  await expect(page.getByText("Rejection received",{exact:true})).toBeVisible();
  await expect(page.getByRole("button",{name:/rejection received/})).toHaveCount(0);
  await expect(page.getByLabel("Application status for viewer-fixture")).toHaveCount(0);
});
