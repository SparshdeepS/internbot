import { Plus, RefreshCw, Star, Trash2 } from "lucide-react";
import { useState } from "react";
import { api, useApi, type Employers, type Source } from "../api";
import { ago, num, PLATFORMS } from "../format";
import { Button, Empty, Loading, Notice, Num, Problem, Text, Toggle } from "../ui";

export function SourcesPage({ running }: { running: boolean }) {
  const { data, error, reload } = useApi<Source[]>("/sources", 5000);
  const [url, setUrl] = useState("");
  const [company, setCompany] = useState("");
  const [watch, setWatch] = useState(false);
  const [minutes, setMinutes] = useState<number | null>(null);
  return (
    <div className="stack">
      <div className="head" style={{ marginBottom: 0 }}><div><h1>Sources</h1><p>Places the agent checks for new internships. Starred companies are checked, scored and prepared first.</p></div></div>
      <Found running={running} />
      <section className="panel stack"><h2>Add one yourself</h2>
        <div className="grid">
          <Text label="Address" wide value={url} set={setUrl} placeholder="https://boards.greenhouse.io/company" hint="A job board on Greenhouse, Lever, Ashby, SmartRecruiters or Workday, a company career page, or a GitHub list such as owner/repository." />
          <Text label="Company name" value={company} set={setCompany} hint="Optional" /><Num label="Check every (minutes)" value={minutes} set={setMinutes} min={5} placeholder="Default" hint="Empty uses the value in Settings" />
        </div>
        <Toggle label="Put this company on my watchlist" value={watch} set={setWatch} />
        <div><Button look="primary" icon={Plus} disabled={url.trim().length < 3} run={async () => { await api("POST", "/sources", { url, company, watchlisted: watch, interval_minutes: minutes }); setUrl(""); setCompany(""); setWatch(false); setMinutes(null); }} done="Source added">Add source</Button></div>
      </section>
      {error && <Problem text={error} retry={reload} />}
      <div className="panel flush">{!data ? <Loading /> : data.length === 0 ? <Empty title="None added by you"><p>Add a company you care about above, or star one the agent found.</p></Empty> : (
        <div className="scroll"><table><thead><tr><th>Watch</th><th>Source</th><th className="n">Listings</th><th>Last check</th><th className="hide-s">Every</th><th>On</th><th><span className="sr">Actions</span></th></tr></thead>
          <tbody>{data.map((s) => (
            <tr key={s.id}>
              <td><Button look="quiet" aria-pressed={s.watchlisted} aria-label={s.watchlisted ? "Remove from watchlist" : "Add to watchlist"} run={() => api("PATCH", `/sources/${s.id}`, { watchlisted: !s.watchlisted })}><Star size={16} fill={s.watchlisted ? "var(--warn)" : "none"} color={s.watchlisted ? "var(--warn)" : "var(--ink-3)"} /></Button></td>
              <td style={{ maxWidth: 420, overflowWrap: "anywhere" }}><b>{s.company || s.token}</b><div className="dim">{PLATFORMS[s.platform] ?? s.platform}{s.company && <>, <span className="url" title={s.token}>{s.token}</span></>}</div>{s.last_error && <div style={{ color: "var(--bad)" }}>{s.last_error}</div>}</td>
              <td className="n">{num(s.listings)}</td><td className="soft" style={{ whiteSpace: "nowrap" }}>{s.last_run_at ? ago(s.last_run_at) : "Not yet"}</td><td className="soft hide-s">{s.interval_minutes ? `${s.interval_minutes} min` : "Default"}</td>
              <td><span className="toggle"><input type="checkbox" role="switch" aria-label={`Check ${s.company || s.token}`} checked={s.enabled} onChange={async (e) => { await api("PATCH", `/sources/${s.id}`, { enabled: e.target.checked }); void reload(); }} /></span></td>
              <td><span className="row" style={{ flexWrap: "nowrap", gap: 2 }}><Button look="quiet" icon={RefreshCw} aria-label="Check now" title={running ? "Check now" : "Start the agent to check now"} disabled={!running} run={() => api("POST", `/sources/${s.id}/run`)} done="Checking now" /><Button look="quiet" icon={Trash2} aria-label="Delete source" run={async () => { if (confirm("Delete this source? Internships already found are kept.")) await api("DELETE", `/sources/${s.id}`); }} /></span></td>
            </tr>
          ))}</tbody></table></div>
      )}</div>
    </div>
  );
}

/** Employers the agent finds by itself. */
function Found({ running }: { running: boolean }) {
  const [q, setQ] = useState("");
  const { data: f, error, reload } = useApi<Employers>(`/employers?q=${encodeURIComponent(q)}`, 5000);
  if (!f) return error ? <Problem text={error} retry={reload} /> : <section className="panel"><Loading rows={2} /></section>;
  return (
    <section className="panel stack">
      <Toggle label="Find employers for me" value={f.enabled} set={async (v) => { await api("PUT", "/employers", { enabled: v }); void reload(); }} hint={`Learns employers from public internship lists, then checks each one's own job board every ${f.interval_hours} hours.`} />
      {f.enabled && !running && f.total === 0 && <Notice tone="calm">Start the agent with the button at the top, and it begins looking.</Notice>}
      {f.total > 0 && <>
        <dl className="stats">
          <div><dt>Employers found</dt><dd>{num(f.total)}</dd></div>
          <div><dt>Internships from them</dt><dd>{num(f.internships)}</dd></div>
          <div><dt>Checked in the last {f.interval_hours} hours</dt><dd>{num(f.checked)} <span>of {num(f.active)}</span></dd></div>
        </dl>
        <div className="meter" aria-hidden><i style={{ width: `${f.active ? Math.min(100, (100 * f.checked) / f.active) : 0}%` }} /></div>
        <details><summary>Browse employers</summary><div className="stack" style={{ marginTop: 12 }}>
          <Text label="Search by name" type="search" value={q} set={setQ} hint="Shows up to 25, most internships first. Star one to check it as often as your own sources." />
          {f.items.length === 0 ? <p className="dim">No employer matches that name.</p> : <ul className="list">{f.items.map((s) => (
            <li key={s.id}><div><b>{s.company || s.token}</b><p className="dim">{PLATFORMS[s.platform] ?? s.platform}, {num(s.listings)} internships, {!s.enabled ? "not checked" : s.last_run_at ? `checked ${ago(s.last_run_at)}` : "waiting for its first check"}</p></div>
              <span className="row" style={{ flexWrap: "nowrap", gap: 2 }}>
                <Button look="quiet" aria-pressed={s.watchlisted} aria-label={`${s.watchlisted ? "Remove" : "Add"} ${s.company || s.token} ${s.watchlisted ? "from" : "to"} watchlist`} run={async () => { await api("PATCH", `/sources/${s.id}`, { watchlisted: !s.watchlisted }); void reload(); }}><Star size={16} fill={s.watchlisted ? "var(--warn)" : "none"} color={s.watchlisted ? "var(--warn)" : "var(--ink-3)"} /></Button>
                <span className="toggle"><input type="checkbox" role="switch" aria-label={`Check ${s.company || s.token}`} checked={s.enabled} onChange={async (e) => { await api("PATCH", `/sources/${s.id}`, { enabled: e.target.checked }); void reload(); }} /></span>
              </span></li>
          ))}</ul>}
        </div></details>
      </>}
    </section>
  );
}
