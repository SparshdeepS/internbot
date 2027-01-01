import { Activity, BriefcaseBusiness, FileText, Inbox, LayoutDashboard, LogOut, OctagonX, Pause, Play, Rss, Settings as Cog, UserRound, type LucideIcon } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { api, useApi, type Overview as Data } from "./api";
import { DocumentsPage } from "./pages/Documents";
import { InternshipPage } from "./pages/Internship";
import { InternshipsPage } from "./pages/Internships";
import { LogPage } from "./pages/Log";
import { OverviewPage } from "./pages/Overview";
import { ProfilePage } from "./pages/Profile";
import { ReviewPage } from "./pages/Review";
import { SettingsPage } from "./pages/Settings";
import { SourcesPage } from "./pages/Sources";
import { Button, Text } from "./ui";

const NAV: [string, string, LucideIcon][] = [
  ["overview", "Overview", LayoutDashboard], ["review", "Needs you", Inbox], ["internships", "Internships", BriefcaseBusiness], ["log", "Live log", Activity],
  ["profile", "Profile", UserRound], ["documents", "Documents", FileText], ["sources", "Sources", Rss], ["settings", "Settings", Cog],
];
const MODES: Record<string, string> = { discovery: "Discovery only", prepare: "Prepares, you submit", autonomous: "Autonomous" };

export function useRoute() {
  const read = () => location.hash.replace(/^#\/?/, "") || "overview";
  const [hash, set] = useState(read);
  useEffect(() => {
    let current = read();
    const on = () => {
      const next = read();
      const leaving = next.split(/[/?]/)[0] !== current.split(/[/?]/)[0];
      // Tabs within a page keep their edits; another page would drop them.
      if (leaving && document.body.dataset.unsaved && !confirm("Leave without saving your changes?")) { history.replaceState(null, "", `#/${current}`); return; }
      current = next;
      set(next);
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  const [path, query = ""] = hash.split("?");
  const [page, id] = path.split("/");
  return { page, id, query: new URLSearchParams(query) };
}

export function App() {
  const [signedIn, set] = useState<boolean | null>(null);
  useEffect(() => {
    api<{ authenticated: boolean }>("GET", "/session").then((r) => set(r.authenticated), () => set(false));
    const out = () => set(false);
    window.addEventListener("signed-out", out);
    return () => window.removeEventListener("signed-out", out);
  }, []);
  if (signedIn === null) return null;
  return signedIn ? <Shell /> : <Login done={() => set(true)} />;
}

function Login({ done }: { done: () => void }) {
  const [token, setToken] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    try { await api("POST", "/login", { token: token.trim() }); done(); } catch (err) { setError((err as Error).message); setBusy(false); }
  };
  return (
    <div className="login">
      <form onSubmit={submit}>
        <div className="stack" style={{ gap: 14 }}><img src="/favicon.svg" width="40" height="40" alt="" /><div><h1>Internship agent</h1><p className="soft">Paste the login token from the window that started the agent. Running <code>internagent token</code> shows it too.</p></div></div>
        <Text label="Login token" type="password" autoFocus autoComplete="current-password" value={token} set={setToken} aria-invalid={!!error} hint={error && <span style={{ color: "var(--bad)" }}>{error}</span>} />
        <button className="btn primary" disabled={!token.trim() || busy}>{busy ? "Signing in" : "Sign in"}</button>
      </form>
    </div>
  );
}

function Shell() {
  const route = useRoute();
  const overview = useApi<Data>("/overview", 4000);
  const o = overview.data;
  const name = NAV.find(([k]) => k === route.page)?.[1];
  const nav = useRef<HTMLElement>(null);
  // On a narrow screen the menu scrolls sideways, so the current page is brought into view.
  useEffect(() => {
    const here = nav.current?.querySelector<HTMLElement>("[aria-current]");
    if (here && nav.current) nav.current.scrollLeft = here.offsetLeft - (nav.current.clientWidth - here.offsetWidth) / 2;
  }, [route.page, !!o]);
  useEffect(() => { document.title = `${o?.totals.review ? `(${o.totals.review}) ` : ""}${name ?? "Internship"} · Internship agent`; }, [name, o?.totals.review]);
  return (
    <div className="shell">
      <nav className="side" aria-label="Main" ref={nav}>
        <div className="brand"><img src="/favicon.svg" width="22" height="22" alt="" />Internship agent</div>
        {NAV.map(([key, label, Icon]) => (
          <a key={key} href={`#/${key}`} aria-current={route.page === key ? "page" : undefined}>
            <Icon size={17} aria-hidden />{label}
            {key === "review" && !!o?.totals.review && <span className="count">{o.totals.review}</span>}
          </a>
        ))}
        <div className="foot"><Button look="quiet" icon={LogOut} run={async () => { await api("POST", "/logout"); window.dispatchEvent(new Event("signed-out")); }}>Sign out</Button></div>
      </nav>
      <div>
        <div className="bar">
          {o && <>
            <span className={`state ${o.agent_state}`}>{{ running: "Running", paused: "Paused", stopped: "Stopped" }[o.agent_state]}</span>
            <a className="soft" href="#/settings" title="Change what the agent may do">{MODES[o.mode]}</a>
            <span className="dim hide-m">{o.today.submitted} of {o.today.limit} submitted today</span>
            {!o.real_submissions && <span className="dim hide-m" title="The agent fills in forms and never presses submit on a real site">Fill only: you press submit</span>}
            {o.agent_state === "running" && o.workers.length === 0 && <span className="tag bad">No worker is running</span>}
            <span className="push row">
              {o.agent_state === "running"
                ? <Button icon={Pause} run={() => api("POST", "/agent/pause")}>Pause</Button>
                : <Button look="primary" icon={Play} run={() => api("POST", "/agent/start")}>{o.agent_state === "stopped" ? "Resume" : "Start"}</Button>}
              {o.agent_state !== "stopped" && <Button look="danger" icon={OctagonX} title="Cancels all work at once" run={() => api("POST", "/agent/stop")} done="Stopped. Nothing runs until you resume.">Emergency stop</Button>}
            </span>
          </>}
        </div>
        <main key={route.page === "internships" ? `internships${route.id ?? ""}` : route.page}>
          {route.page === "internships" && route.id ? <InternshipPage id={Number(route.id)} />
            : route.page === "internships" ? <InternshipsPage />
            : route.page === "review" ? <ReviewPage selected={route.id ? Number(route.id) : null} count={o?.totals.review ?? 0} maybeCount={o?.totals.maybe ?? 0} />
            : route.page === "log" ? <LogPage />
            : route.page === "profile" ? <ProfilePage tab={route.id} />
            : route.page === "documents" ? <DocumentsPage />
            : route.page === "sources" ? <SourcesPage running={o?.agent_state === "running"} />
            : route.page === "settings" ? <SettingsPage query={route.query} real={o?.real_submissions ?? false} />
            : <OverviewPage {...overview} />}
        </main>
      </div>
    </div>
  );
}
