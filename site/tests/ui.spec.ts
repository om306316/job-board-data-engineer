import { test, expect, type Page, type Route } from "@playwright/test";
import { mkdirSync } from "node:fs";
import { execFileSync } from "node:child_process";
import path from "node:path";
const project = "demo-data-engineer-job-radar";
// Fixtures discovered on a past day, so they only land in "New openings for today" when a test says so.
const earlier = {foundOn:"2025-01-01",firstDiscovered:"2025-01-01T06:00:00Z"};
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
async function savedMethod(id: string) {
  const response = await fetch(`${base}/applications/${id}`,{headers:{Authorization:"Bearer owner"}});
  return response.ok ? (await response.json()).fields.method?.stringValue : undefined;
}
function statusButton(page: Page, id: string, method: string) {
  const labels: Record<string,string> = {"not-applied":"Not applied",applied:"Applied",referral:"Referral applied",both:"Both"};
  if (!labels[method]) throw new Error("Unknown synthetic application method: " + method);
  return page.getByRole("group",{name:`Application status for ${id}`,exact:true})
    .getByRole("button",{name:labels[method],exact:true});
}
async function signInAs(page: Page, email: string) {
  await page.route("**/config.json", route=>route.fulfill({json:{
    apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true,
  }}));
  await page.route("http://127.0.0.1:9099/**/accounts:signInWithIdp*", async route => {
    const body = route.request().postDataJSON();
    const parameters = new URLSearchParams(body.postBody);
    parameters.set("id_token", JSON.stringify({sub:`synthetic-${email}`,email,email_verified:true}));
    await route.continue({postData:JSON.stringify({...body,postBody:parameters.toString()})});
  });
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
}
test("two private co-owners independently share controls and preserve tracking across a real backend refresh", async ({browser}, testInfo) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{emails:["owner@example.com","second-owner@example.com"]});
  const root = path.resolve("..");
  const run = (phase: string) => JSON.parse(execFileSync(process.env.PYTHON || "python",
    [path.resolve("tests","sync_fixture.py"), phase, testInfo.outputPath("state")],
    {cwd:root,env:{...process.env,PYTHONPATH:root},encoding:"utf8"}));
  expect(run("first")).toEqual({jobWrites:2,repeatWrites:0,outbox:0});
  const contexts = await Promise.all([browser.newContext({reducedMotion:"reduce"}), browser.newContext({reducedMotion:"reduce"})]);
  try {
    const [first, second] = await Promise.all(contexts.map(context=>context.newPage()));
    const membershipReads: string[] = [];
    for (const page of [first, second]) {
      page.on("request", request => {
        if (request.postData()?.includes("/privateConfig/")) membershipReads.push(request.url());
      });
      await page.clock.setFixedTime(new Date("2026-12-01T04:15:00Z"));
    }
    await signInAs(first, "owner@example.com");
    await signInAs(second, "second-owner@example.com");
    for (const page of [first, second]) {
      await expect(page.getByLabel("Application status for three")).toBeVisible();
      await expect(page.getByRole("link",{name:/Run refresh on GitHub/})).toHaveAttribute("href",
        "https://github.com/om306316/job-board-data-engineer/actions/workflows/refresh.yml");
      await page.getByRole("textbox",{name:"Search openings"}).fill("Databricks");
      await page.getByRole("combobox",{name:"Location",exact:true}).selectOption("Pune, India");
      await expect(page.locator('[data-job-id="three"]')).toBeVisible();
      await page.getByRole("button",{name:"Reset filters",exact:true}).click();
    }
    await statusButton(first,"three","applied").click();
    for (const page of [first, second]) await page.getByRole("button",{name:/^Applied 1/}).click();
    await expect(statusButton(second,"three","applied")).toHaveAttribute("aria-pressed","true");
    const documents = await (await fetch(`${base}/applications`,{headers:{Authorization:"Bearer owner"}})).json();
    const savedId = documents.documents[0].name.split("/").pop();
    const original = await application(savedId);
    await statusButton(second,"three","referral").click();
    for (const page of [first, second]) await page.getByRole("button",{name:/^Referral applied 1/}).click();
    await expect(statusButton(first,"three","referral")).toHaveAttribute("aria-pressed","true");
    await statusButton(second,"three","both").click();
    await expect(statusButton(first,"three","both")).toHaveAttribute("aria-pressed","true");
    await second.getByRole("button",{name:"Mark rejection received",exact:true}).click();
    await expect(first.getByRole("button",{name:"Rejection received · Undo",exact:true})).toBeVisible();
    expect((await application(savedId)).appliedAt).toEqual(original.appliedAt);
    // The first owner's stale Undo must not erase the second owner's newer method/outcome.
    await first.getByRole("button",{name:"Undo",exact:true}).click();
    await expect(first.getByRole("alert")).toContainText("This application has changed");
    await second.getByRole("button",{name:"Undo",exact:true}).click();
    await expect(statusButton(first,"three","referral")).toHaveAttribute("aria-pressed","true");
    expect((await application(savedId)).rejectionReceived.booleanValue).toBe(true);
    await statusButton(first,"three","both").click();
    await second.getByRole("button",{name:"Rejection received · Undo",exact:true}).click();
    await expect(first.getByRole("button",{name:"Mark rejection received",exact:true})).toBeVisible();
    const history = await application(savedId);
    for (const page of [first, second]) await page.getByRole("button",{name:/^Jobs \d/}).click();
    const dismiss = second.locator('[data-job-id="four"]').getByRole("button",{name:"Remove listing",exact:true});
    await dismiss.click();
    await expect(first.locator('[data-job-id="four"]')).toHaveCount(0);
    await second.getByRole("button",{name:"Undo",exact:true}).click();
    await expect(first.locator('[data-job-id="four"]')).toBeVisible();
    await dismiss.click();
    expect(run("second")).toEqual({jobWrites:1,repeatWrites:0,outbox:0});
    for (const page of [first, second]) {
      await page.clock.setFixedTime(new Date("2026-12-02T04:15:00Z"));
      await page.reload();
      await expect(page.locator('[data-job-id="new"]')).toBeVisible();
      await expect(page.locator('[data-job-id="four"]')).toHaveCount(0);
      await page.getByRole("button",{name:/^Applied 1/}).click();
      await expect(statusButton(page,"three","both")).toHaveAttribute("aria-pressed","true");
    }
    expect(await application(savedId)).toEqual(history);
    expect(membershipReads).toEqual([]);
  } finally {
    await Promise.all(contexts.map(context=>context.close()));
  }
});
test("the restored site-only backend snapshot drives baseline, exact locations, eligibility and fit", async ({page}, testInfo) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const root = path.resolve("..");
  const run = (phase: string) => JSON.parse(execFileSync(process.env.PYTHON || "python",
    [path.resolve("tests","sync_fixture.py"), phase, testInfo.outputPath("state")],
    {cwd:root,env:{...process.env,PYTHONPATH:root},encoding:"utf8"}));
  expect(run("first")).toEqual({jobWrites:2,repeatWrites:0,outbox:0});
  await page.clock.setFixedTime(new Date("2026-12-01T04:15:00Z"));
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator(".new-section")).toContainText("First scan: newly discovered today, not all newly posted.");
  await expect(page.locator(".new-section .first-scan")).toHaveCount(2);
  await expect(page.locator('[data-job-id="review"]')).toHaveCount(0);
  const three = page.locator('[data-job-id="three"]');
  await expect(three.locator(".fit")).toHaveText("✦ Strong fit");
  await expect(page.locator('[data-job-id="four"] .fit')).toHaveText("Stretch");
  await expect(three.locator(".location p")).toHaveText("Minimum 3 years of data engineering experience required, with 5 years of Databricks preferred.");
  await page.getByRole("combobox",{name:"Location",exact:true}).selectOption("Pune, India");
  await expect(three.locator(".location strong")).toHaveText("Bengaluru, India; Pune, India");
  await statusButton(page,"three","both").click();
  await expect(three).toHaveCount(0);
  const savedDocs = await (await fetch(`${base}/applications`,{headers:{Authorization:"Bearer owner"}})).json();
  expect(savedDocs.documents).toHaveLength(1);
  const savedId = savedDocs.documents[0].name.split("/").pop();
  const history = await application(savedId);
  expect(run("second")).toEqual({jobWrites:1,repeatWrites:0,outbox:0});
  // Deliberately malformed legacy/admin record: the real publisher never emits review candidates.
  await put("trackerJobs","not-confirmed",{jobId:"invalid",title:"Not confirmed",closed:false,tier:"needs_review",fit:"aligned"});
  await page.clock.setFixedTime(new Date("2026-12-02T04:15:00Z"));
  await page.reload();
  await expect(page.locator(".new-section .job-row")).toHaveCount(1);
  await expect(page.locator('.new-section [data-job-id="new"]')).toBeVisible();
  await expect(page.locator(".new-section .first-scan")).toHaveCount(0);
  await expect(page.locator('[data-job-id="invalid"]')).toHaveCount(0);
  await expect(page.locator(".job-row")).toHaveCount(2);
  await page.getByRole("button",{name:/^Referral applied 1/}).click();
  await expect(three).toBeVisible();
  expect(await application(savedId)).toEqual(history);
});
test("open-only loading preserves closed direct/referral history and same-ID reopening", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const fixture = {
    company:"Synthetic fixture",title:"Synthetic data engineer",location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",...earlier,baseline:true,fit:"aligned",fitReasons:[],fitScore:40,
    skills:[],description:"Synthetic query fixture, not a real opening.",
  };
  for (const [id,closed] of [["open",false],["closed-applied",true],["closed-unused",true]] as const) {
    await put("trackerJobs",id,{...fixture,jobId:id,closed,...(closed?{archiveReason:"no_longer_confirmed"}:{})});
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
    await expect(page.locator('[data-job-id="closed-applied"] .closed')).toHaveText("No longer confirmed");
  }
  await put("trackerJobs","closed-applied",{...fixture,jobId:"closed-applied",closed:false});
  await expect(page.locator('[data-job-id="closed-applied"] .closed')).toHaveCount(0);
  await expect(page.locator(".job-row")).toHaveCount(1);
  expect(await application("closed-applied")).toEqual(original);
  await page.reload();
  await page.getByRole("button",{name:/^Applied 1/}).click();
  await expect(page.locator('[data-job-id="closed-applied"]')).toBeVisible();
  await put("trackerJobs","closed-applied",{...fixture,jobId:"closed-applied",closed:true,archiveReason:"absent_from_complete_inventory"});
  await expect(page.locator('[data-job-id="closed-applied"] .closed')).toHaveText("No longer listed");
  await put("trackerJobs","closed-applied",{...fixture,jobId:"closed-applied",closed:true});
  await expect(page.locator('[data-job-id="closed-applied"] .closed')).toHaveText("Archived");
  await expect(page.getByText(/employer-confirmed|Closed by employer/i)).toHaveCount(0);
  expect(await application("closed-applied")).toEqual(original);
});
test("Remove listing persists across refreshes without deleting jobs or application history", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const fixture = {
    company:"Synthetic dismissal fixture",title:"Data Engineer",location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",...earlier,baseline:true,fit:"strong",fitReasons:[],fitScore:50,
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
  const remove = old.getByRole("button",{name:"Remove listing",exact:true});
  const apply = old.getByRole("link",{name:"Apply on official site ↗",exact:true});
  const controls = old.getByRole("group",{name:"Application status for old-id",exact:true});
  await expect(controls.getByRole("button")).toHaveCount(4);
  await expect(old.getByRole("combobox")).toHaveCount(0);
  await expect(statusButton(page,"old-id","not-applied")).toHaveAttribute("aria-pressed","true");
  await statusButton(page,"old-id","not-applied").click();
  await expect(page.locator(".toast")).toHaveCount(0);
  expect((await fetch(`${base}/applications/old-id`,{headers:{Authorization:"Bearer owner"}})).status).toBe(404);
  const screenshots = path.resolve("..",".tracker","screenshots");
  mkdirSync(screenshots,{recursive:true});
  for (const [label,width,height] of [["tablet",820,900],["narrow",320,700],["laptop",1024,768],["desktop",1440,1100],["mobile",390,844]] as const) {
    await page.setViewportSize({width,height});
    const [removeBox,applyBox] = await Promise.all([remove.boundingBox(),apply.boundingBox()]);
    if (!removeBox || !applyBox) throw new Error("Missing opening action layout bounds");
    expect(applyBox.height).toBeGreaterThanOrEqual(48);
    expect(Math.abs(applyBox.y - removeBox.y)).toBeLessThan(1);
    expect(Math.abs(applyBox.width - removeBox.width)).toBeLessThan(1);
    expect(Math.abs(applyBox.height - removeBox.height)).toBeLessThan(1);
    expect(applyBox.x + applyBox.width).toBeLessThan(removeBox.x);
    expect(removeBox.x + removeBox.width).toBeLessThanOrEqual(width);
    const rows = new Set<number>();
    for (const button of await controls.getByRole("button").all()) {
      const box = await button.boundingBox();
      if (!box) throw new Error("Missing tracking button layout bounds");
      expect(box.width).toBeGreaterThanOrEqual(44);
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.x).toBeGreaterThanOrEqual(applyBox.x);
      expect(box.x + box.width).toBeLessThanOrEqual(removeBox.x + removeBox.width + 1);
      rows.add(Math.round(box.y));
    }
    expect(rows.size).toBe(label === "narrow" ? 2 : 1);
    if (width >= 1024) {
      const heading = page.getByRole("table",{name:"Strong fits"}).getByRole("columnheader",{name:"APPLY / TRACK"});
      const headingBox = await heading.boundingBox();
      if (!headingBox) throw new Error("Missing action column header bounds");
      expect(Math.abs(applyBox.x - headingBox.x)).toBeLessThan(1);
    }
    expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(width);
    if (label !== "desktop" && label !== "mobile") continue;
    for (const theme of ["dark","light"]) {
      if (await page.locator("html").getAttribute("data-theme") !== theme) {
        await page.getByRole("button",{name:"Toggle color theme"}).click();
      }
      const accent = await page.locator(".primary").evaluate(element => getComputedStyle(element).backgroundColor);
      await expect(apply).toHaveCSS("background-color",accent);
      await expect(statusButton(page,"old-id","not-applied")).toHaveCSS("background-color",accent);
      await old.screenshot({path:path.join(screenshots,`data-action-buttons-${theme}-${label}.png`),animations:"disabled"});
    }
  }
  await old.getByRole("button",{name:"Remove listing",exact:true}).click();
  await expect(old).toHaveCount(0);
  await expect(page.locator('[data-job-id="new-id"]')).toBeVisible();
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(old).toBeVisible();
  await expect(page.getByText("Opening restored to your list.")).toBeVisible();
  await old.getByRole("button",{name:"Remove listing",exact:true}).click();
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
  await put("trackerJobs","old-id",{...fixture,jobId:"old-id",title:"Refreshed Data Engineer"});
  await put("trackerMeta","status",{...metadata,lastRefreshed:"2026-12-01T04:00:00Z"});
  await page.reload();
  await expect(page.locator(".job-row")).toHaveCount(1);
  await expect(page.locator('[data-job-id="new-id"]')).toBeVisible();
  await expect(old).toHaveCount(0);
  for (const name of [/^Applied 2/,/^Referral applied 2/]) {
    await page.getByRole("button",{name}).click();
    await expect(page.locator(".job-row")).toHaveCount(2);
    await expect(page.locator('[data-job-id="both"]')).toBeVisible();
    await expect(page.getByRole("button",{name:"Remove listing",exact:true})).toHaveCount(0);
  }
  for (const method of ["direct","referral","both"]) expect(await application(method)).toEqual(history[method]);
});
test("Data Engineering openings stay visible, stretch and unavailable experience are honest, and hidden or archived history is kept", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const fixture = {
    company:"Synthetic title-scope fixture",location:"India",applyUrl:"https://example.com/fixture",
    arrangement:"Unavailable",posted:"Unavailable",...earlier,
    baseline:true,fit:"aligned",fitReasons:[],fitScore:40,skills:["Python","SQL"],closed:false,
    experience:"3 years",description:"Synthetic title-scope fixture, not a real opening.",
  };
  for (const [id,title,extra] of [
    ["strong","Data Engineer II",{fit:"strong",experience:"2-4 years"}],
    ["stretch","Senior Data Engineer",{fit:"strong",minimumExperience:4,experience:"4+ years"}],
    ["unknown-years","Data Platform Engineer",{experience:"Unavailable"}],
    ["adjacent","Analytics Engineer",{employment:"Full-time",updated:"2026-11-20",
      verificationEvidence:["Builds Spark ETL pipelines on Azure"]}],
    ["history","Data Engineer",{closed:true,archiveReason:"absent_from_complete_inventory"}],
    ["hidden","Data Engineer",{}],
  ] as [string,string,Record<string,unknown>][]) await put("trackerJobs",id,{...fixture,jobId:id,title,...extra});
  await put("applications","history",{
    applied:true,method:"both",appliedAt:new Date("2025-01-01T00:00:00Z"),
    rejectionReceived:false,rejectedAt:null,
  });
  await put("applications","hidden",{
    applied:true,method:"direct",appliedAt:new Date("2025-01-05T00:00:00Z"),
    rejectionReceived:false,rejectedAt:null,
  });
  await put("openingDismissals","hidden",{dismissedAt:new Date("2025-01-06T00:00:00Z")});
  const original = await application("history");
  await put("trackerMeta","status",{syncSchema:1,lastRefreshed:"2026-12-01T02:00:00Z",complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator(".job-row")).toHaveCount(4);
  await page.reload();
  await expect(page.locator(".job-row")).toHaveCount(4);
  const strong = page.getByRole("table",{name:"Strong fits"});
  expect(await strong.locator(".job-row").evaluateAll(nodes=>nodes.map(n=>n.getAttribute("data-job-id")))).toEqual(["strong"]);
  await expect(strong.locator(".fit")).toHaveText("✦ Strong fit");
  const other = page.getByRole("table",{name:"Other openings aligning"});
  expect((await other.locator(".job-row").evaluateAll(nodes=>nodes.map(n=>n.getAttribute("data-job-id")))).sort()).toEqual(["adjacent","stretch","unknown-years"]);
  await expect(page.locator('[data-job-id="stretch"] .fit')).toHaveText("Stretch");
  await expect(page.locator('[data-job-id="adjacent"] .fit')).toHaveText("Aligned");
  await expect(page.locator('[data-job-id="unknown-years"] .location')).toContainText("Experience unavailable");
  await expect(page.locator('[data-job-id="adjacent"] .location')).toContainText("Full-time");
  await page.locator('[data-job-id="adjacent"] summary').click();
  await expect(page.locator('[data-job-id="adjacent"] .evidence')).toContainText("Builds Spark ETL pipelines on Azure");
  await expect(page.locator('[data-job-id="adjacent"] .evidence')).toContainText("Employer listing updated");
  await expect(page.locator('[data-job-id="hidden"]')).toHaveCount(0);
  await expect(page.locator('[data-job-id="history"]')).toHaveCount(0);
  for (const name of [/^Applied 2/,/^Referral applied 1/]) {
    await page.getByRole("button",{name}).click();
    await expect(page.locator('[data-job-id="history"] .closed')).toHaveText("No longer listed");
  }
  await page.getByRole("button",{name:/^Applied 2/}).click();
  await expect(page.locator('[data-job-id="hidden"]')).toBeVisible();
  await expect(page.locator('[data-job-id="history"]')).toBeVisible();
  expect(await application("history")).toEqual(original);
});
test("Data Engineer Job Radar shares its visible mark with the browser favicon in both themes", async ({page}) => {
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.emulateMedia({reducedMotion:"reduce"});
  await page.goto("/");
  await expect(page).toHaveTitle("Data Engineer Job Radar");
  await expect(page.getByRole("link",{name:/Data Engineer Job Radar/})).toBeVisible();
  await expect(page.getByText("Official openings for Python, SQL, Spark and Azure data work.")).toBeVisible();
  await expect(page.getByText("Job Radar brings it all into focus.")).toHaveCount(0);
  const icon = page.locator('link[rel="icon"]');
  await expect(icon).toHaveAttribute("type","image/svg+xml");
  await expect(icon).toHaveAttribute("href","/job-radar.svg");
  const mark = page.locator(".brand-mark");
  await expect(mark).toHaveAttribute("src",await icon.getAttribute("href") as string);
  expect(await mark.evaluate(image => (image as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
  const asset = await page.request.get("/job-radar.svg");
  expect(asset.ok()).toBe(true);
  expect(asset.headers()["content-type"]).toContain("image/svg+xml");
  expect(await asset.text()).toContain("<title>Data Engineer Job Radar</title>");
  await page.getByRole("button",{name:"Toggle color theme"}).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme","light");
  await expect(mark).toBeVisible();
  await page.setViewportSize({width:390,height:844});
  await expect(page.getByRole("link",{name:/Data Engineer Job Radar/})).toBeVisible();
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBe(390);
});
test("legacy direct, referral and Both share one record and preserve history through method changes", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  for (const id of ["legacy","direct","referral","both"]) await put("trackerJobs",id,{
    jobId:id,company:"Synthetic fixture",title:`Synthetic ${id} data engineer`,location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",...earlier,baseline:true,fit:"strong",fitReasons:[],fitScore:50,
    skills:["Python"],closed:false,description:"Synthetic method fixture, not a real opening.",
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
    await statusButton(page,id,method).click();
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
  await expect(statusButton(page,"legacy","applied")).toHaveAttribute("aria-pressed","true");
  await statusButton(page,"legacy","applied").click();
  expect(await application("legacy")).toEqual(original);
  await statusButton(page,"legacy","both").focus();
  await expect(statusButton(page,"legacy","both")).toBeFocused();
  await statusButton(page,"legacy","both").press("Space");
  await expect(referralTab).toHaveText("Referral applied 3");
  expect(await application("legacy")).toEqual({...original,method:{stringValue:"both"}});
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(statusButton(page,"legacy","applied")).toHaveAttribute("aria-pressed","true");
  expect(await application("legacy")).toEqual({...original,method:{stringValue:"direct"}});
  await statusButton(page,"legacy","both").press("Enter");
  await referralTab.click();
  await expect(page.locator(".job-row")).toHaveCount(3);
  await expect(page.locator('[data-job-id="both"]')).toHaveCount(1);
  await expect(page.locator('[data-job-id="direct"]')).toHaveCount(0);
  await expect(page.locator('[data-job-id="legacy"]')).toHaveClass(/rejected/);
  await statusButton(page,"legacy","referral").click();
  await expect(directTab).toHaveText("Applied 2");
  expect(await application("legacy")).toEqual({...original,method:{stringValue:"referral"}});
  await page.reload();
  await referralTab.click();
  await expect(statusButton(page,"legacy","referral")).toHaveAttribute("aria-pressed","true");
  await statusButton(page,"legacy","both").click();
  const legacy = page.locator('[data-job-id="legacy"]');
  await legacy.getByRole("button",{name:/Rejection received/}).click();
  await expect(legacy).not.toHaveClass(/rejected/);
  // Method undo must not restore an outcome changed independently afterward.
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(statusButton(page,"legacy","referral")).toHaveAttribute("aria-pressed","true");
  expect((await application("legacy")).rejectionReceived.booleanValue).toBe(false);
  expect((await application("legacy")).appliedAt).toEqual(original.appliedAt);
  await statusButton(page,"legacy","both").click();
  await expect(statusButton(page,"legacy","both")).toBeEnabled();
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
  await statusButton(page,"legacy","not-applied").click();
  await expect(legacy).toHaveCount(0);
  expect(await application("legacy")).toEqual({
    applied:{booleanValue:false},appliedAt:{nullValue:null},rejectionReceived:{booleanValue:false},rejectedAt:{nullValue:null},
  });
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(statusButton(page,"legacy","both")).toHaveAttribute("aria-pressed","true");
  expect((await application("legacy")).method).toEqual(saved.method);
  const all = await (await fetch(`${base}/applications`,{headers:{Authorization:"Bearer owner"}})).json();
  expect(all.documents).toHaveLength(4);
});
test("owner flows, live sections, persistence, mobile and reduced motion", async ({page}) => {
  page.on("pageerror", error => console.error("Browser error:", error.message));
  page.on("console", message => { if (message.type() === "error") console.error(message.text()); });
  const day = new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
  const fixture = (discovered: {foundOn:string;firstDiscovered:string}, fit: string, jobId: string) => ({
    ...discovered, baseline:false, fit, jobId, company:"Example test fixture", title:"Data Engineer",
    applyUrl:"https://example.com/test-fixture", location:"India", experience:"3 years",
    posted:"Unavailable", arrangement:"Unavailable", description:"Synthetic UI-test fixture, not a real opening.",
    fitReasons:["Test fixture"], fitScore:50,skills:["Python"],closed:false,
  });
  const seed = {
    today:day, jobs:{
      new:fixture({foundOn:day,firstDiscovered:new Date().toISOString()},"strong","new"),
      old:fixture(earlier,"strong","old"),
      aligned:fixture(earlier,"aligned","aligned"),
    } as Record<string,any>,
    meta:{lastRefreshed:new Date().toISOString(),complete:2,companies:2,limitations:["Test fixture"]},
  };
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  for (const [id, job] of Object.entries(seed.jobs)) await put("trackerJobs",id,job as Record<string,unknown>);
  await put("trackerMeta","status",seed.meta);
  const entries = Object.entries(seed.jobs);
  const newJobs = entries.filter(([,j]) => j.foundOn === seed.today);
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
  await statusButton(page,job.jobId,"applied").click();
  await expect(page.locator(`[data-job-id="${job.jobId}"]`)).toHaveCount(0);
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(page.locator(`[data-job-id="${job.jobId}"]`)).toHaveCount(1);
  await statusButton(page,job.jobId,"applied").click();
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
  await statusButton(page,job.jobId,"not-applied").click();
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
  for (const [key, record] of newJobs) await put("trackerJobs",key,{...record,...earlier});
  await expect(section).toContainText("No new discoveries to show.");
  await expect(section).toContainText("Nothing newly discovered today. Last checked:");
  await expect(page.getByText("You're all caught up.")).toHaveCount(0);
  await put("trackerMeta","status",{...seed.meta,complete:1});
  await expect(section).toContainText("not an all-clear");
  await put("trackerMeta","status",seed.meta);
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
  await expect(page.getByText("No new discoveries to show.")).toHaveCount(0);
  await page.unroute("http://127.0.0.1:8080/**");
  for (const route of held) await route.continue();
  await expect(page.getByRole("alert")).toContainText("private workspace could not be loaded");
  await expect(page.getByLabel("Your search at a glance")).toHaveCount(0);
  await expect(page.getByText("No new discoveries to show.")).toHaveCount(0);
  await expect(page.getByRole("button",{name:/Refresh openings/})).toBeDisabled();
  await expect(page.getByRole("button",{name:"Retry workspace"})).toBeVisible();
  await put("privateConfig","owner",{email:"owner@example.com"});
  await page.getByRole("button",{name:"Retry workspace"}).click();
  await expect(page.getByText("Workspace setup is not finished.")).toBeVisible();
  await expect(page.getByLabel("Your search at a glance")).toHaveCount(0);
  await expect(page.getByText("No new discoveries to show.")).toHaveCount(0);
  await expect(page.getByRole("button",{name:/Refresh openings/})).toBeDisabled();
  await put("trackerMeta","status",{lastRefreshed:new Date().toISOString(),complete:2,companies:2});
  await expect(page.getByLabel("Your search at a glance")).toBeVisible();
  await expect(page.getByText("No new discoveries to show.")).toBeVisible();
  await expect(page.getByText("Nothing newly discovered today. Last checked:")).toBeVisible();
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
    ...row,...(row.jobId.startsWith("new")?{foundOn:day,firstDiscovered:new Date().toISOString()}:earlier),baseline:false,company:"Synthetic fixture",title:"Data Engineer",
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
  await statusButton(page,"new-recent","applied").click();
  await statusButton(page,"new-old","applied").click();
  await page.getByRole("button",{name:/^Applied \d/}).click();
  await expect(page.locator(".job-row")).toHaveCount(2);
  expect(await page.locator(".job-row").evaluateAll(nodes=>nodes.map(n=>n.getAttribute("data-job-id")))).toEqual(["new-old","new-recent"]);
});

test("first scan says newly discovered, and future official dates are never replaced by discovery dates in filters", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  const day = new Intl.DateTimeFormat("en-CA",{timeZone:"Asia/Kolkata",year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
  const now = new Date().toISOString();
  const rows: Record<string,unknown>[] = [
    {jobId:"scan",fit:"aligned",baseline:true,posted:"2000-01-01",foundOn:day,firstDiscovered:now},
    {jobId:"future",fit:"strong",baseline:false,posted:"2099-01-01",...earlier},
    {jobId:"posted",fit:"strong",baseline:false,posted:day,...earlier},
  ];
  for (const row of rows) await put("trackerJobs",row.jobId as string,{
    company:"Synthetic fixture",title:"Data Engineer",applyUrl:"https://example.com/fixture",location:"India",
    experience:"Unavailable",arrangement:"Unavailable",description:"Synthetic first-scan fixture, not a real opening.",
    fitReasons:[],fitScore:50,skills:[],closed:false,...row,
  });
  await put("trackerMeta","status",{lastRefreshed:now,complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator(".job-row")).toHaveCount(3);
  await expect(page.locator(".new-section")).toContainText("First scan: newly discovered today, not all newly posted.");
  await expect(page.locator('[data-job-id="scan"] .first-scan')).toHaveText("First scan: newly discovered, not necessarily newly posted");
  await expect(page.locator('[data-job-id="scan"] .date-cell')).toContainText("POSTED");
  await expect(page.locator('[data-job-id="future"] .date-cell')).toContainText("DISCOVERED");
  await expect(page.locator('[data-job-id="future"] .date-cell')).toContainText("Official posting date is in the future and not used");
  await expect(page.locator('[data-job-id="future"] .location')).toContainText("Experience unavailable");
  await page.getByRole("combobox",{name:"Posted",exact:true}).selectOption("30");
  await expect(page.locator('[data-job-id="future"]')).toHaveCount(0);
  await expect(page.locator('[data-job-id="scan"]')).toHaveCount(0);
  await expect(page.locator('[data-job-id="posted"]')).toBeVisible();
  await expect(page.locator(".job-row")).toHaveCount(1);
});

test("company, individual location and posted filters combine with search and reset on mobile", async ({page}) => {
    await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
    await put("privateConfig","owner",{email:"owner@example.com"});
    await page.clock.setFixedTime(new Date("2026-12-01T02:00:00Z"));
    const rows = [
      {jobId:"new-old",baseline:false,fit:"strong"},
      {jobId:"new-recent",baseline:false,fit:"strong",posted:"2026-12-01T01:00:00Z",skills:["Spark"]},
      {jobId:"strong",baseline:false,fit:"strong",...earlier},
      {jobId:"aligned",baseline:false,fit:"aligned",...earlier},
      {jobId:"before-midnight",baseline:false,fit:"strong",posted:"2026-11-30T18:29:59.999Z",...earlier},
      {jobId:"unknown-posted",baseline:false,fit:"strong",posted:"Unavailable",...earlier},
      {jobId:"other-company",baseline:false,fit:"strong",company:"Other fixture",...earlier},
      {jobId:"other-location",baseline:false,fit:"aligned",location:"Bengaluru, India",...earlier},
    ];
    for (const row of rows) await put("trackerJobs",row.jobId,{
      company:"Example fixture",location:"Bengaluru, India; Hyderabad, India",foundOn:"2026-12-01",
      firstDiscovered:"2026-12-01T01:30:00Z",posted:"2026-11-30T18:30:00Z",skills:["Python"],
      title:"Data Engineer",applyUrl:"https://example.com/fixture",experience:"3 years",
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
    await page.getByRole("textbox",{name:"Search openings"}).fill("Python");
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
    jobId:"viewer-fixture",company:"Synthetic fixture",title:"Data Engineer",location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",...earlier,baseline:false,fit:"strong",fitReasons:[],fitScore:50,
    skills:["Python"],closed:false,description:"Synthetic viewer fixture, not a real opening.",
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
  await expect(page.getByRole("button",{name:"Remove listing",exact:true})).toHaveCount(0);
  await page.getByRole("combobox",{name:"Company",exact:true}).selectOption("Synthetic fixture");
  await page.getByRole("textbox",{name:"Search openings"}).fill("Python");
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

test("an unapproved verified Google account is denied and sees no workspace data", async ({page}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  await put("privateConfig","viewers",{emails:["viewer@example.com"]});
  await put("trackerJobs","private-fixture",{
    jobId:"private-fixture",company:"Synthetic fixture",title:"Data Engineer",location:"India",
    applyUrl:"https://example.com/fixture",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",...earlier,baseline:false,fit:"strong",fitReasons:[],fitScore:50,
    skills:["Python"],closed:false,description:"Synthetic private fixture, not a real opening.",
  });
  await put("trackerMeta","status",{lastRefreshed:"2026-12-01T02:00:00Z",refreshMode:"cloud",complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  await page.route("http://127.0.0.1:9099/**/accounts:signInWithIdp*", async route => {
    const body = route.request().postDataJSON();
    const parameters = new URLSearchParams(body.postBody);
    parameters.set("id_token", JSON.stringify({sub:"synthetic-stranger",email:"stranger@example.com",email_verified:true}));
    await route.continue({postData:JSON.stringify({...body,postBody:parameters.toString()})});
  });
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.getByRole("alert")).toContainText("private workspace could not be loaded");
  await expect(page.locator(".job-row")).toHaveCount(0);
  await expect(page.getByText("Synthetic private fixture")).toHaveCount(0);
  await expect(page.getByLabel("Your search at a glance")).toHaveCount(0);
  await expect(page.getByText("No new discoveries to show.")).toHaveCount(0);
  await expect(page.getByText("Read-only workspace access")).toHaveCount(0);
  await expect(page.getByRole("link",{name:/Run refresh on GitHub/})).toHaveCount(0);
  await expect(page.getByRole("button",{name:/Refresh openings/})).toBeDisabled();
  await expect(page.getByRole("button",{name:"Retry workspace"})).toBeVisible();
});

test("tracking, rejection and dismissal are bookkeeping only and never reach an external site", async ({page, context}) => {
  await fetch(`http://127.0.0.1:8080/emulator/v1/projects/${project}/databases/(default)/documents`, {method:"DELETE"});
  await put("privateConfig","owner",{email:"owner@example.com"});
  for (const id of ["track","dismiss"]) await put("trackerJobs",id,{
    jobId:id,company:"Synthetic fixture",title:"Data Engineer",location:"India",
    applyUrl:"https://example.com/apply-must-not-be-visited",experience:"3 years",arrangement:"Unavailable",
    posted:"Unavailable",...earlier,baseline:false,fit:"strong",fitReasons:[],fitScore:50,
    skills:["Python"],closed:false,description:"Synthetic bookkeeping fixture, not a real opening.",
  });
  await put("trackerMeta","status",{lastRefreshed:new Date().toISOString(),complete:1,companies:1});
  await page.route("**/config.json", route=>route.fulfill({json:{apiKey:"demo-key",authDomain:`${project}.firebaseapp.com`,projectId:project,emulator:true}}));
  const external: string[] = [];
  const opened: string[] = [];
  page.on("request", request => { if (!/^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?\//.test(request.url())) external.push(request.url()); });
  await page.goto("/");
  await page.getByRole("button",{name:/Continue with Google/}).click();
  await expect(page.locator(".job-row")).toHaveCount(2);
  context.on("page", popup => opened.push(popup.url()));
  const address = page.url();
  const row = page.locator('[data-job-id="track"]');
  const held: Route[] = [];
  const commits = (url: URL) => url.origin === "http://127.0.0.1:8080" && url.pathname.endsWith(":commit");
  await page.route(commits, route => { held.push(route); });
  await statusButton(page,"track","applied").click();
  await expect.poll(() => held.length).toBe(1);
  for (const button of await row.getByRole("group",{name:"Application status for track"}).getByRole("button").all()) {
    await expect(button).toBeDisabled();
  }
  await expect(row.getByRole("button",{name:"Remove listing",exact:true})).toBeDisabled();
  await page.unroute(commits);
  await held[0].continue();
  await expect.poll(() => savedMethod("track")).toBe("direct");
  await page.getByRole("button",{name:/^Applied \d/}).click();
  await expect(row).toBeVisible();
  await statusButton(page,"track","referral").click();
  await expect.poll(() => savedMethod("track")).toBe("referral");
  await page.getByRole("button",{name:/^Referral applied \d/}).click();
  await expect(row).toBeVisible();
  await statusButton(page,"track","both").click();
  await expect.poll(() => savedMethod("track")).toBe("both");
  await expect(row).toBeVisible();
  await page.getByRole("button",{name:/^Applied \d/}).click();
  await expect(row).toBeVisible();
  await page.getByRole("button",{name:"Mark rejection received"}).click();
  await expect(row).toHaveClass(/rejected/);
  await page.getByRole("button",{name:/Rejection received/}).click();
  await expect(row).not.toHaveClass(/rejected/);
  await statusButton(page,"track","not-applied").click();
  await expect(row).toHaveCount(0);
  await page.getByRole("button",{name:/^Jobs \d/}).click();
  await expect(page.locator('[data-job-id="track"]')).toBeVisible();
  await page.locator('[data-job-id="dismiss"]').getByRole("button",{name:"Remove listing",exact:true}).click();
  await expect(page.getByText("Removed from your openings, not from tracker history.")).toBeVisible();
  await expect(page.locator('[data-job-id="dismiss"]')).toHaveCount(0);
  await page.getByRole("button",{name:"Undo",exact:true}).click();
  await expect(page.getByText("Opening restored to your list.")).toBeVisible();
  await expect(page.locator('[data-job-id="dismiss"]')).toBeVisible();
  expect(opened).toEqual([]);
  expect(external.filter(url => url.includes("example.com"))).toEqual([]);
});
