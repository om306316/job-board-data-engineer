import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { GoogleAuthProvider, onAuthStateChanged, signInWithCredential, signInWithPopup, signOut, type User } from "firebase/auth";
import { collection, deleteDoc, doc, onSnapshot, query, runTransaction, serverTimestamp, setDoc, where, type Timestamp } from "firebase/firestore";
import { connect, type Connection } from "./firebase";
import { discoveredDay, newestFirst, officialDate, openingDate, postedStatus } from "./dates";
import { emptyFilters, experienceText, fitOf, indiaDay, jobLocations, matchesJobFilters } from "./filters";
import "./style.css";

const REFRESH_WORKFLOW_URL = "https://github.com/om306316/job-board-data-engineer/actions/workflows/refresh.yml";
type Job = {
  id: string; company: string; jobId: string; title: string; applyUrl: string;
  location: string; experience: string; posted: string; arrangement: string;
  description: string; tier: string; fit: string; fitReasons: string[]; minimumExperience?: number | null;
  fitScore: number; skills: string[]; foundOn: string; firstDiscovered?: string; baseline: boolean; closed: boolean;
  archiveReason: string; employment: string; updated: string; evidence: string[];
};
const text = (value: unknown) => typeof value === "string" ? value : "";
const list = (value: unknown) => Array.isArray(value) ? value.filter((item): item is string => typeof item === "string" && !!item.trim()) : [];
// Tolerate incomplete records so one malformed job cannot blank the workspace.
const toJob = (data: Record<string, unknown>, id: string): Job => ({
  id, company: text(data.company), jobId: text(data.jobId) || id, title: text(data.title), applyUrl: text(data.applyUrl),
  location: text(data.location), experience: text(data.experience), posted: text(data.posted), arrangement: text(data.arrangement),
  description: text(data.description), tier: text(data.tier), fit: text(data.fit), fitReasons: list(data.fitReasons),
  minimumExperience: typeof data.minimumExperience === "number" && Number.isInteger(data.minimumExperience)
    ? data.minimumExperience : data.minimumExperience === undefined ? undefined : null,
  fitScore: Number(data.fitScore) || 0, skills: list(data.skills), foundOn: text(data.foundOn),
  firstDiscovered: text(data.firstDiscovered) || undefined, baseline: data.baseline === true, closed: data.closed === true,
  archiveReason: text(data.archiveReason), employment: text(data.employment), updated: text(data.updated),
  evidence: typeof data.verificationEvidence === "string" ? list([data.verificationEvidence]) : list(data.verificationEvidence),
});
// Archived history is not always an employer-confirmed closure, so label by the recorded reason.
const archiveLabel = (job: Job) => job.archiveReason === "absent_from_complete_inventory" ? "No longer listed"
  : job.archiveReason === "no_longer_confirmed" ? "No longer confirmed" : "Archived";

type Method = "direct" | "referral" | "both";
type Application = { applied: boolean; appliedAt: Timestamp | null; rejectionReceived: boolean; rejectedAt: Timestamp | null; method?: Method };
const methodOf = (application?: Application): Method => application?.method || "direct";
const methodLabel = (method: Method) => method === "both" ? "Both" : method === "referral" ? "Referral applied" : "Applied";
type Meta = { lastRefreshed?: string; complete?: number; companies?: number; limitations?: string[]; refreshState?: string; lastRequest?: string; refreshMode?: string; manualRefreshUrl?: string };
const emptyApplication = (): Application => ({ applied: false, appliedAt: null, rejectionReceived: false, rejectedAt: null });
const today = () => indiaDay();
const dateOnly = (timestamp: number) => new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium" }).format(timestamp);
function formatTime(value?: string | Timestamp | null) {
  if (!value) return "Unavailable";
  const date = typeof value === "string" ? new Date(value) : value.toDate();
  if (Number.isNaN(date.getTime())) return "Unavailable";
  return new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }).format(date) + " IST";
}
// Exact first-discovered time when recorded, otherwise the stored India calendar day.
function discoveredText(job: Job) {
  if (officialDate(job.firstDiscovered) !== undefined) return formatTime(job.firstDiscovered);
  const day = officialDate(job.foundOn);
  return day === undefined ? "Unavailable" : dateOnly(day);
}
function Counter({ value }: { value: number }) {
  const [shown, setShown] = useState(value);
  const prior = useRef(value);
  useEffect(() => {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) { setShown(value); return; }
    let frame = 0;
    const from = prior.current, start = performance.now();
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / 400);
      setShown(Math.round(from + (value - from) * (1 - (1 - p) ** 3)));
      if (p < 1) frame = requestAnimationFrame(tick);
      else prior.current = value;
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [value]);
  return <>{shown}</>;
}
function App() {
  const [connection, setConnection] = useState<Connection>();
  const [user, setUser] = useState<User | null>(null);
  const [canEdit, setCanEdit] = useState(false);
  const [authReady, setAuthReady] = useState(false);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [applications, setApplications] = useState<Record<string, Application>>({});
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [meta, setMeta] = useState<Meta>({});
  const [requested, setRequested] = useState<Timestamp | null>(null);
  const [tab, setTab] = useState<"jobs" | "applied" | "referral">("jobs");
  const [search, setSearch] = useState("");
  const [filters, setFilters] = useState(emptyFilters);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [workspaceError, setWorkspaceError] = useState("");
  const [workspaceAttempt, setWorkspaceAttempt] = useState(0);
  const [pending, setPending] = useState<Set<string>>(new Set());
  const [leaving, setLeaving] = useState<Set<string>>(new Set());
  const [toast, setToast] = useState<{ text: string; undo?: () => Promise<void> }>();
  const [day, setDay] = useState(today);
  const searchInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.key === "/" && !(event.target instanceof HTMLInputElement)
          && !(event.target instanceof HTMLTextAreaElement) && !(event.target instanceof HTMLSelectElement)) {
        event.preventDefault(); searchInput.current?.focus();
      }
    };
    addEventListener("keydown", shortcut);
    return () => removeEventListener("keydown", shortcut);
  }, []);
  useEffect(() => {
    const timer = setInterval(() => setDay(today()), 60_000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    let stop: (() => void) | undefined, disposed = false;
    connect().then(c => {
      if (disposed) return;
      setConnection(c);
      stop = onAuthStateChanged(c.auth, value => { setUser(value); setAuthReady(true); });
    }).catch(e => { setError(String(e.message)); setAuthReady(true); });
    return () => { disposed = true; stop?.(); };
  }, []);
  useEffect(() => {
    setJobs([]); setApplications({}); setDismissed(new Set()); setMeta({}); setRequested(null); setCanEdit(false); setError(""); setToast(undefined); setLoading(true); setWorkspaceError("");
    if (!user || !connection) return;
    const confirmed = new Set<string>();
    let readFailed = false, disposed = false;
    const ready = (name: string, fromCache: boolean) => {
      if (!fromCache) confirmed.add(name);
      if (!disposed && !readFailed && confirmed.size === 6) setLoading(false);
    };
    const failed = (e: Error) => {
      if (disposed) return;
      readFailed = true;
      setWorkspaceError("Signed in, but the private workspace could not be loaded. The tracker administrator may need to finish owner access and the first sync. " + e.message);
      setLoading(false);
    };
    let stopJobs: (() => void) | undefined, openOnly: boolean | undefined;
    let rows: Job[] = [], appRows: Record<string, Application> = {};
    let haveJobs = false, haveApplications = false, jobsFromServer = false;
    const closedRows = new Map<string, Job>(), closedStops = new Map<string, () => void>();
    const closedFromServer = new Set<string>();
    const reconcileJobs = () => {
      if (disposed || !haveJobs || !haveApplications) return;
      const visible = new Set(rows.map(row => row.id));
      const wanted = new Set(openOnly ? Object.keys(appRows).filter(id => appRows[id].applied && !visible.has(id)) : []);
      for (const [id, stop] of closedStops) {
        if (!wanted.has(id)) {
          stop(); closedStops.delete(id); closedRows.delete(id); closedFromServer.delete(id);
        }
      }
      for (const id of wanted) {
        if (!closedStops.has(id)) {
          closedStops.set(id, onSnapshot(doc(connection.db, "trackerJobs", id), { includeMetadataChanges: true }, snapshot => {
            if (disposed) return;
            if (snapshot.exists()) closedRows.set(id, toJob(snapshot.data(), id));
            else closedRows.delete(id);
            if (!snapshot.metadata.fromCache) closedFromServer.add(id);
            reconcileJobs();
          }, failed));
        }
      }
      setJobs([...rows, ...Array.from(closedRows.values()).filter(row => !visible.has(row.id))]);
      if (jobsFromServer && Array.from(wanted).every(id => closedFromServer.has(id))) ready("jobs", false);
      else confirmed.delete("jobs");
    };
    const stops = [
      onSnapshot(doc(connection.db, "accessChecks", "owner"), { includeMetadataChanges: true }, snapshot => {
        if (disposed || snapshot.metadata.fromCache) return;
        setCanEdit(true); ready("access", false);
      }, e => {
        if (disposed) return;
        setCanEdit(false);
        if (e.code === "permission-denied") ready("access", false);
        else failed(e);
      }),
      onSnapshot(collection(connection.db, "applications"), { includeMetadataChanges: true }, snapshot => {
        appRows = Object.fromEntries(snapshot.docs.map(d => [d.id, d.data() as Application]));
        haveApplications = true; setApplications(appRows); reconcileJobs();
        ready("applications", snapshot.metadata.fromCache);
      }, failed),
      onSnapshot(collection(connection.db, "openingDismissals"), { includeMetadataChanges: true }, snapshot => {
        setDismissed(new Set(snapshot.docs.map(d => d.id)));
        ready("dismissals", snapshot.metadata.fromCache);
      }, failed),
      onSnapshot(doc(connection.db, "trackerMeta", "status"), { includeMetadataChanges: true }, snapshot => {
        const data = snapshot.data() || {};
        setMeta(data); ready("meta", snapshot.metadata.fromCache);
        const nextOpenOnly = data.syncSchema === 1;
        if (nextOpenOnly !== openOnly) {
          stopJobs?.(); openOnly = nextOpenOnly; haveJobs = false; jobsFromServer = false;
          const jobs = collection(connection.db, "trackerJobs");
          stopJobs = onSnapshot(openOnly ? query(jobs, where("closed", "==", false)) : jobs,
            { includeMetadataChanges: true }, snapshot => {
              rows = snapshot.docs.map(d => toJob(d.data(), d.id));
              haveJobs = true; jobsFromServer = !snapshot.metadata.fromCache; reconcileJobs();
            }, failed);
        }
      }, failed),
      onSnapshot(doc(connection.db, "refreshRequests", "current"), { includeMetadataChanges: true }, snapshot => {
        setRequested(snapshot.data()?.requestedAt || null); ready("request", snapshot.metadata.fromCache);
      }, failed),
    ];
    return () => {
      disposed = true; stops.forEach(stop => stop()); stopJobs?.();
      closedStops.forEach(stop => stop());
    };
  }, [connection, user, workspaceAttempt]);
  async function login() {
    if (!connection) return;
    setError("");
    try {
      if (connection.emulator) {
        const credential = GoogleAuthProvider.credential(JSON.stringify({ sub: "local-owner", email: "owner@example.com", email_verified: true }));
        await signInWithCredential(connection.auth, credential);
      } else await signInWithPopup(connection.auth, new GoogleAuthProvider());
    } catch (e) { setError((e as Error).message); }
  }
  async function update(job: Job, method: Method | null) {
    if (!canEdit) { setError("Only workspace owners can edit application status."); return; }
    if (!connection || pending.has(job.id)) return;
    const ref = doc(connection.db, "applications", job.id);
    let previous = emptyApplication();
    setPending(s => new Set(s).add(job.id));
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) setLeaving(s => new Set(s).add(job.id));
    try {
      await new Promise(resolve => setTimeout(resolve, matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 160));
      await runTransaction(connection.db, async transaction => {
        previous = (await transaction.get(ref)).data() as Application || emptyApplication();
        transaction.set(ref, method === null ? emptyApplication() : previous.applied
          ? { ...previous, method }
          : { applied: true, method, appliedAt: serverTimestamp(), rejectionReceived: false, rejectedAt: null });
      });
      setToast({ text: method ? `Marked ${methodLabel(method)} in this tracker only.` : "Moved back to your openings. Application status and rejection cleared.", undo: async () => {
        await runTransaction(connection.db, async transaction => {
          const current = (await transaction.get(ref)).data() as Application | undefined;
          if (!current || current.applied !== (method !== null) || (method && methodOf(current) !== method)
              || (method && !previous.applied && current.rejectionReceived)) {
            throw new Error("This application has changed. Choose its method again instead.");
          }
          if (method && previous.applied) {
            // Undo only the method, not any outcome recorded since that change.
            transaction.set(ref, { ...current, method: methodOf(previous) });
          } else {
            // Reapplying after a reset requires new server timestamps.
            transaction.set(ref, previous.applied
              ? { ...previous, appliedAt: serverTimestamp(), rejectedAt: previous.rejectionReceived ? serverTimestamp() : null }
              : emptyApplication());
          }
        });
        setToast({ text: "Change undone." });
      } });
    } catch (e) { setError("Could not save application status: " + (e as Error).message); }
    finally {
      setPending(s => { const next = new Set(s); next.delete(job.id); return next; });
      setLeaving(s => { const next = new Set(s); next.delete(job.id); return next; });
    }
  }
  async function rejection(job: Job) {
    if (!canEdit) { setError("Only workspace owners can edit application status."); return; }
    if (!connection || pending.has(job.id)) return;
    setPending(s => new Set(s).add(job.id));
    try {
      const ref = doc(connection.db, "applications", job.id);
      await runTransaction(connection.db, async transaction => {
        const previous = (await transaction.get(ref)).data() as Application | undefined;
        if (!previous?.applied) throw new Error("Mark this application before recording an outcome.");
        transaction.set(ref, {
          ...previous, rejectionReceived: !previous.rejectionReceived,
          rejectedAt: previous.rejectionReceived ? null : serverTimestamp(),
        });
      });
    } catch (e) { setError("Could not save rejection status: " + (e as Error).message); }
    finally { setPending(s => { const next = new Set(s); next.delete(job.id); return next; }); }
  }
  async function dismissOpening(job: Job) {
    if (!canEdit) { setError("Only workspace owners can remove an opening."); return; }
    if (!connection || pending.has(job.id)) return;
    const ref = doc(connection.db, "openingDismissals", job.id);
    setPending(s => new Set(s).add(job.id));
    try {
      await setDoc(ref, { dismissedAt: serverTimestamp() });
      setToast({ text: "Removed from your openings, not from tracker history.", undo: async () => {
        await deleteDoc(ref);
        setToast({ text: "Opening restored to your list." });
      } });
    } catch (e) { setError("Could not remove opening: " + (e as Error).message); }
    finally { setPending(s => { const next = new Set(s); next.delete(job.id); return next; }); }
  }
  async function refresh() {
    if (!canEdit) { setError("Only workspace owners can request a refresh."); return; }
    if (!connection) return;
    try { await setDoc(doc(connection.db, "refreshRequests", "current"), { requestedAt: serverTimestamp() }); }
    catch (e) { setError("Could not request refresh: " + (e as Error).message); }
  }
  function theme() {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next; localStorage.setItem("opening-theme", next);
  }
  const open = jobs.filter(j => !j.closed && fitOf(j) !== "unconfirmed" && !applications[j.id]?.applied && !dismissed.has(j.id));
  const applied = jobs.filter(j => applications[j.id]?.applied);
  const directApplied = applied.filter(j => methodOf(applications[j.id]) !== "referral");
  const referralApplied = applied.filter(j => methodOf(applications[j.id]) !== "direct");
  // New means first discovered on today's India calendar day, whether or not it was posted today.
  const isNew = (j: Job) => discoveredDay(j) === day;
  const matches = (j: Job) => `${j.title} ${j.company} ${j.location} ${j.skills.join(" ")}`.toLowerCase().includes(search.toLowerCase());
  const filteredOpen = open.filter(j => matches(j) && matchesJobFilters(j, filters, day));
  const companies = [...new Set([...open.map(j => j.company), filters.company].filter(Boolean))].sort((a,b) => a.localeCompare(b));
  const locations = [...new Set([...open.flatMap(j => jobLocations(j.location)), filters.location].filter(Boolean))].sort((a,b) => a.localeCompare(b));
  const hasFilters = !!(filters.company || filters.location || filters.postedDays);
  const filtered = !!search || (tab === "jobs" && hasFilters);
  const sort = newestFirst(day);
  const newRows = filteredOpen.filter(isNew).sort(sort);
  const sections: [string, Job[], string][] = tab !== "jobs"
    ? [[tab === "applied" ? "Applied" : "Referral applied", (tab === "applied" ? directApplied : referralApplied).filter(matches).sort((a,b) => (applications[b.id]?.appliedAt?.toMillis() || 0) - (applications[a.id]?.appliedAt?.toMillis() || 0)), "Both appears in each tab, with one shared application record."]]
    : [
      ["New openings for today", newRows, newRows.some(j => j.baseline)
        ? "First scan: newly discovered today, not all newly posted. Never repeated below."
        : "Newly discovered today (IST), not necessarily posted today. Never repeated below."],
      ["Strong fits", filteredOpen.filter(j => !isNew(j) && fitOf(j) === "strong").sort(sort), "A small shortlist backed by verified data engineering duties and your core stack."],
      ["Other openings aligning", filteredOpen.filter(j => !isNew(j) && fitOf(j) !== "strong").sort(sort), "Adjacent or stretch roles worth a closer look. Check the experience each one asks for."],
    ];
  const waiting = requested && (!meta.lastRequest || requested.toMillis() > new Date(meta.lastRequest).getTime());
  const workspaceReady = !loading && !workspaceError && !!meta.lastRefreshed;
  const cloud = meta.refreshMode === "cloud";
  const incomplete = typeof meta.complete === "number" && typeof meta.companies === "number" && meta.complete < meta.companies;
  const syncState = workspaceError ? "Workspace access unavailable"
    : loading ? "Connecting to your private workspace…"
    : !workspaceReady ? "Workspace setup needs the first tracker sync"
    : meta.refreshState === "running" ? (cloud ? "GitHub is searching official portals…" : "Tracker is searching official portals…")
    : meta.refreshState === "failed" ? (cloud ? "Last refresh failed. Check the GitHub workflow run, then try again. Last good refresh " : "Refresh failed. Restart the tracker on your PC and try again. Last good refresh ") + formatTime(meta.lastRefreshed)
    : cloud ? "Refreshed on GitHub when run · manual runs need GitHub sign-in · Last refreshed " + formatTime(meta.lastRefreshed)
    : waiting ? "Waiting for the tracker on your PC"
    : "Last refreshed " + formatTime(meta.lastRefreshed);
  const emptyNew = incomplete || meta.refreshState === "failed"
    ? "Nothing newly discovered in the sources checked. Some sources are incomplete or failed, so this is not an all-clear. Last checked: "
    : "Nothing newly discovered today. Last checked: ";
  return <div className="shell">
    <header className="topbar"><a className="brand" href="/"><img className="brand-mark" src="/job-radar.svg" alt="" width="36" height="36"/>Data Engineer Job Radar<span className="brand-note">PIPELINES · PLATFORMS</span></a>
      <div className="top-actions"><button className="icon-button" onClick={theme} aria-label="Toggle color theme">◐</button>{user && <button className="quiet" onClick={() => signOut(connection!.auth)}>Sign out</button>}</div>
    </header>
    {!user ? <main className="sign-in">
      <span className="eyebrow"><span className="dot"/> DATA ENGINEERING, VERIFIED</span>
      <h1>Data engineering roles,<br/><span>checked at the source.</span></h1>
      <p>Official openings for Python, SQL, Spark and Azure data work.<br/>Newly discovered, shortlisted and tracked in one private place.</p>
      <button className="primary" disabled={!connection || !authReady} onClick={login}><span>G</span> Continue with Google <span>↗</span></button>
      <small>Private by design. Only approved Google accounts get in.</small>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="sign-in-decoration"><span>01 / DISCOVER</span><span>02 / SHORTLIST</span><span>03 / TRACK</span></div>
    </main> : <main>
      <section className="hero"><div><span className="eyebrow"><span className="dot"/> OFFICIAL SOURCES, A FOCUSED SEARCH</span>
        <h1>Your next data role<br/><span>starts here.</span></h1><p>Pipelines, platforms and customer data, matched to what you have built.</p></div>
        <div className="hero-aside"><span className="today-label">{new Intl.DateTimeFormat("en-IN", { day: "numeric", month: "long", timeZone: "Asia/Kolkata" }).format(new Date())}</span>
          {workspaceReady && !canEdit ? <span className="viewer-note">Read-only workspace access</span> : workspaceReady && cloud
            ? <a className="primary" href={REFRESH_WORKFLOW_URL} target="_blank" rel="noopener noreferrer">Run refresh on GitHub ↗</a>
            : <button className="primary" onClick={refresh} disabled={!workspaceReady || !canEdit || !!waiting || meta.refreshState === "running"}><span className={meta.refreshState === "running" ? "spin" : ""}>↻</span> Refresh openings</button>}
          <span className="sync-state" role="status">{syncState}</span></div>
      </section>
      {workspaceError ? <section className="error" role="alert">{workspaceError}<button className="quiet" onClick={() => setWorkspaceAttempt(n => n + 1)}>Retry workspace</button></section>
        : loading ? <div className="skeletons" aria-label="Loading openings">{[1,2,3].map(n => <div key={n}/>)}</div>
        : !workspaceReady ? <section className="empty" role="status"><div><strong>Workspace setup is not finished.</strong><p>The first tracker sync has not completed. No job counts are available yet.</p><button className="quiet" onClick={() => setWorkspaceAttempt(n => n + 1)}>Retry workspace</button></div></section> : null}
      {error && <div className="error" role="alert">{error}<button className="quiet" onClick={() => setError("")}>Dismiss</button></div>}
      {workspaceReady && <>
      <section className="stats" aria-label="Your search at a glance">
        <div><span>OPEN ROLES</span><strong><Counter value={open.length}/><i>↗</i></strong><small>Verified on official sources, not yet tracked.</small></div>
        <div><span>NEW TODAY</span><strong className="accent"><Counter value={open.filter(isNew).length}/><i>✦</i></strong><small>Discovered today in IST, not necessarily posted today.</small></div>
        <div><span>APPLICATIONS SENT</span><strong key={applied.length} className="bump"><Counter value={applied.length}/><i>↗</i></strong><small>Tracked here as bookkeeping only.</small></div>
      </section>
      <div className="workspace-bar"><nav className="tabs" aria-label="Job views">
        <button aria-pressed={tab === "jobs"} className={tab === "jobs" ? "active" : ""} onClick={() => setTab("jobs")}>Jobs <span>{open.length}</span></button>
        <button aria-pressed={tab === "applied"} className={tab === "applied" ? "active" : ""} onClick={() => setTab("applied")}>Applied <span>{directApplied.length}</span></button>
        <button aria-pressed={tab === "referral"} className={tab === "referral" ? "active" : ""} onClick={() => setTab("referral")}>Referral applied <span>{referralApplied.length}</span></button>
      </nav><label className="search"><span>⌕</span><input ref={searchInput} aria-label="Search openings" placeholder="Role, company or technology" value={search} onChange={e => setSearch(e.target.value)}/><kbd>/</kbd></label></div>
      <p className="tracking-note">Mark Applied (direct), Referral applied, or Both to update this tracker only. Use Apply on official site to apply externally; no applications or referral messages are sent here. Remove listing hides a row from this workspace's openings, not the employer site or application history. Undo is available after removal.</p>
      {tab === "jobs" && <>
        <div className="job-filters" role="group" aria-label="Filter jobs">
          <label><span>Company</span><select value={filters.company} onChange={e => setFilters(f => ({ ...f, company: e.target.value }))}>
            <option value="">All companies</option>{companies.map(company => <option key={company}>{company}</option>)}
          </select></label>
          <label><span>Location</span><select value={filters.location} onChange={e => setFilters(f => ({ ...f, location: e.target.value }))}>
            <option value="">All locations</option>{locations.map(location => <option key={location}>{location}</option>)}
          </select></label>
          <label><span>Posted</span><select value={filters.postedDays} onChange={e => setFilters(f => ({ ...f, postedDays: Number(e.target.value) }))}>
            <option value={0}>Any time</option><option value={1}>Today (IST)</option>
            <option value={7}>Last 7 days</option><option value={30}>Last 30 days</option>
          </select></label>
          <button className="quiet reset-filters" disabled={!hasFilters && !search} onClick={() => { setFilters(emptyFilters()); setSearch(""); }}>Reset filters</button>
        </div>
        <div className="filter-summary"><span role="status">Showing {filteredOpen.length} of {open.length} openings</span><span>Posted dates use India Standard Time. Unknown, future or invalid official dates are excluded when a time filter is selected.</span></div>
      </>}
      <div key={tab} className="sections">{sections.map(([title, rows, subtitle], section) => <section key={title} className={"job-section " + (section === 0 && tab === "jobs" ? "new-section" : "")}>
          <div className="section-title"><div><h2>{title}{title === "New openings for today" && <span className="new-indicator"/>}<span className="count">{rows.length}</span></h2><p>{subtitle}</p></div><span className="section-index">0{section + 1}</span></div>
          {!rows.length ? <div className="empty"><span>✧</span><div><strong>{filtered ? "No matches in this section." : tab !== "jobs" ? "Your first tracked application belongs here." : title === "New openings for today" ? "No new discoveries to show." : "Nothing in this shortlist just yet."}</strong><p>{filtered ? "Try another filter or search, or reset filters to see all openings." : title === "New openings for today" ? emptyNew + formatTime(meta.lastRefreshed) : tab !== "jobs" ? "Mark an opening as Applied, Referral applied or Both and it will be kept here." : "Other sections hold the rest of your openings."}</p></div></div> :
          <div className="job-table" role="table" aria-label={title}><div className={"table-head " + (tab !== "jobs" ? "applied-grid" : "")} role="row"><span role="columnheader">OPPORTUNITY</span><span role="columnheader">LOCATION & EXPERIENCE</span><span role="columnheader">{tab !== "jobs" ? "APPLICATION" : "POSTED / DISCOVERED"}</span><span role="columnheader">APPLY / TRACK</span></div>
            {rows.map((job, index) => {
              const application = applications[job.id];
              const date = openingDate(job, day);
              const fit = fitOf(job);
              const fitText = { strong: "Strong fit", stretch: "Stretch", aligned: "Aligned", unconfirmed: "Not confirmed" }[fit];
              const status = postedStatus(job.posted, day);
              const evidence = [...job.evidence, ...job.fitReasons];
              return <article role="row" data-job-id={job.jobId} key={job.id} className={`job-row ${tab !== "jobs" ? "applied-grid" : ""} ${application?.rejectionReceived ? "rejected" : ""} ${leaving.has(job.id) ? "leaving" : ""}`} style={{ "--row-delay": `${index * 28}ms`, animation: index < 8 ? undefined : "none" } as React.CSSProperties}>
                <div className="opportunity" role="cell"><div className="company-line"><span className="company-logo">{job.company.slice(0,1)}</span><span>{job.company}</span><span tabIndex={0} className={"fit " + fit} aria-label={fitText + ": " + job.fitReasons.join("; ")} title={job.fitReasons.join("\n")}>{fit === "strong" ? "✦ Strong fit" : fitText}</span>{job.closed && <span className="closed">{archiveLabel(job)}</span>}</div>
                  <a className="job-title" href={/^https:\/\//.test(job.applyUrl) ? job.applyUrl : undefined} target="_blank" rel="noopener noreferrer">{job.title}<span>↗</span></a>
                  <p className="job-description">{job.description}</p><div className="chips">{job.skills.slice(0,3).map(skill => <span key={skill}>{skill}</span>)}                  <span className="job-id">#{job.jobId}</span></div>
                                    {(evidence.length > 0 || officialDate(job.updated) !== undefined) && <details className="evidence"><summary>Source evidence</summary><ul>{evidence.map((item, n) => <li key={n}>{item}</li>)}{officialDate(job.updated) !== undefined && <li>Employer listing updated {dateOnly(officialDate(job.updated)!)}</li>}</ul></details>}</div>
                                  <div className="location" role="cell"><strong>{job.location || "Location unavailable"}</strong><span>{[job.arrangement || "Unavailable", /^unavailable$/i.test(job.employment) ? "" : job.employment].filter(Boolean).join(" · ")}</span><p title={experienceText(job.experience)}>{experienceText(job.experience)}</p></div>
                <div className="date-cell" role="cell">{tab !== "jobs" ? <><span className="mini-label">APPLIED</span><strong>{formatTime(application?.appliedAt)}</strong>{canEdit ? <button className={"rejection-button " + (application?.rejectionReceived ? "is-rejected" : "")} disabled={pending.has(job.id)} onClick={() => rejection(job)}>{application?.rejectionReceived ? "Rejection received · Undo" : "Mark rejection received"}</button> : application?.rejectionReceived && <span>Rejection received</span>}{application?.rejectionReceived && <small>{formatTime(application.rejectedAt)}</small>}</> : <><span className="mini-label">{date.label.toUpperCase()}</span><strong>{date.label === "Posted" ? (job.posted.includes("T") ? formatTime(job.posted) : dateOnly(date.timestamp!)) : discoveredText(job)}</strong><span>{date.label === "Posted" ? "Discovered " + discoveredText(job) : (status === "future" ? "Official posting date is in the future and not used" : "Official posting date unavailable") + "; first-discovered time used for ordering"}</span>{job.baseline && <span className="first-scan">First scan: newly discovered, not necessarily newly posted</span>}</>}</div>
                <div className="status-cell" role="cell">
                  <div className="opening-actions">
                    {/^https:\/\//.test(job.applyUrl) && <a className="official-apply" href={job.applyUrl} target="_blank" rel="noopener noreferrer">Apply on official site&nbsp;↗</a>}
                    {canEdit && tab === "jobs" && <button className="dismiss-opening" disabled={pending.has(job.id)} title="Hide this listing from Jobs. Undo is available; application and discovery history stay unchanged." onClick={() => dismissOpening(job)}>Remove listing</button>}
                  </div>
                  {canEdit ? <div className="tracking-controls"><span className="tracking-label">Mark in tracker</span><div className="status-buttons" role="group" aria-label={`Application status for ${job.jobId}`}>
                    {([null, "direct", "referral", "both"] as const).map(method => {
                      const selected = method === null ? !application?.applied : !!application?.applied && methodOf(application) === method;
                      return <button key={method || "not-applied"} type="button" data-status={method || "not-applied"} aria-pressed={selected} disabled={pending.has(job.id)}
                        title={method === null && application?.applied ? "Move back to Jobs and clear the tracked application and rejection status" : undefined}
                        onClick={() => { if (!selected) update(job, method); }}>{method === null ? "Not applied" : methodLabel(method)}</button>;
                    })}
                  </div></div> : <span className="viewer-status">{application?.applied ? methodLabel(methodOf(application)) : "Not applied"}</span>}
                </div>
              </article>;
            })}
          </div>}
        </section>)}</div>
      <footer><span><span className="dot"/> Official sources. Verified duties.</span><details><summary>{typeof meta.complete === "number" && typeof meta.companies === "number" ? `${meta.complete} of ${meta.companies} sources complete` : "Source coverage unavailable"}</summary><p>{meta.limitations?.join(" · ") || "No source limitations recorded for the last refresh."}</p><p>Incomplete coverage never means no openings. Last refreshed times use India Standard Time.</p></details></footer>
      </>}
    </main>}
    {toast && <div className="toast" role="status"><span>✓</span>{toast.text}{toast.undo && <button onClick={() => toast.undo!().catch(e => setError("Could not undo: " + e.message))}>Undo</button>}<button aria-label="Dismiss notification" onClick={() => setToast(undefined)}>×</button></div>}
  </div>;
}
createRoot(document.getElementById("root")!).render(<App/>);
