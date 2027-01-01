import { SlidersHorizontal, X } from "lucide-react";
import { useEffect, useState } from "react";
import { useApi, type Brief, type Status } from "../api";
import { ago, num, PLATFORMS } from "../format";
import { Empty, Loading, Problem, Score, STATUSES, statusName, StatusTag } from "../ui";

const START = { q: "", status: "", platform: "", score: "", sort: "newest", page: "1" };
type Filters = typeof START;
/** The filters live in the address, so going back from an internship returns to the same list. */
const read = (): Filters => ({ ...START, ...Object.fromEntries([...new URLSearchParams(location.hash.split("?")[1] ?? "")].filter(([k]) => k in START)) });

export function InternshipsPage() {
  const [f, setF] = useState(read);
  const [typed, setTyped] = useState(f.q);
  const change = (patch: Partial<Filters>) => setF((old) => ({ ...old, page: "1", ...patch }));
  useEffect(() => {
    const on = () => { if (/^#\/internships(\?|$)/.test(location.hash)) { const next = read(); setF(next); setTyped(next.q); } };
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);
  useEffect(() => {
    const used = new URLSearchParams(Object.entries(f).filter(([k, v]) => v !== START[k as keyof Filters])).toString();
    history.replaceState(null, "", `#/internships${used && `?${used}`}`);
    sessionStorage.setItem("internships", location.hash);
  }, [f]);
  useEffect(() => { if (typed === f.q) return; const t = setTimeout(() => change({ q: typed }), 250); return () => clearTimeout(t); }, [typed, f.q]);
  const { q, status, platform, score, sort } = f, page = Number(f.page) || 1;
  const params = new URLSearchParams({ q, status, platform, sort, page: String(page) });
  if (score) params.set("min_score", score);
  const { data, error, stale, reload } = useApi<{ total: number; items: Brief[]; platforms: string[] }>(`/internships?${params}`, 8000);
  const pick = (k: keyof Filters) => (e: React.ChangeEvent<HTMLSelectElement>) => change({ [k]: e.target.value });
  const go = (n: number) => { setF({ ...f, page: String(n) }); window.scrollTo(0, 0); };
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / 50));
  const filtered = !!(q || status || platform || score);
  return (
    <>
      <div className="head"><div><h1>Internships</h1><p>{data ? `${num(data.total)} ${filtered ? "match these filters" : "found so far"}` : "Loading"}</p></div><a className="btn" href="#/profile/preferences"><SlidersHorizontal size={15} aria-hidden />What I want</a></div>
      <div className="filters">
        <input type="search" aria-label="Search" placeholder="Company, title or location" value={typed} onChange={(e) => setTyped(e.target.value)} />
        <select aria-label="Status" value={status} onChange={pick("status")}><option value="">Any status</option>{STATUSES.map((s: Status) => <option key={s} value={s}>{statusName(s)}</option>)}</select>
        <select aria-label="Platform" value={platform} onChange={pick("platform")}><option value="">Any platform</option>{data?.platforms.map((p) => <option key={p} value={p}>{PLATFORMS[p] ?? p}</option>)}</select>
        <select aria-label="Minimum score" value={score} onChange={pick("score")}><option value="">Any score</option>{[90, 80, 70, 55].map((n) => <option key={n} value={n}>Score {n} or more</option>)}</select>
        <select aria-label="Sort by" value={sort} onChange={pick("sort")}><option value="newest">Newest first</option><option value="score">Best score first</option><option value="updated">Recently changed</option><option value="company">Company A to Z</option></select>
        {filtered && <button className="btn quiet" onClick={() => { setTyped(""); setF({ ...START, sort }); }}><X size={15} aria-hidden />Clear filters</button>}
      </div>
      {error && <Problem text={error} retry={reload} />}
      <div className={`panel flush ${stale ? "faded" : ""}`}>
        {!data ? <Loading rows={8} /> : data.items.length === 0 ? (
          <Empty title={filtered ? "Nothing matches these filters" : "No internships yet"}>{filtered ? <p>Clear the filters to see everything found so far.</p> : <p>Start the agent with the button at the top. The first listings show up here within a minute.</p>}</Empty>
        ) : (
          <div className="scroll"><table className="jobs">
            <thead><tr><th>Role</th><th className="hide-s">Location</th><th>Score</th><th>Status</th><th className="hide-s">Platform</th><th className="hide-s">Posted</th></tr></thead>
            <tbody>{data.items.map((j) => (
              <tr key={j.id} className="go" onClick={(e) => { if (!(e.target as HTMLElement).closest("a")) location.hash = `#/internships/${j.id}`; }}>
                <td style={{ maxWidth: 380 }}><a className="name" href={`#/internships/${j.id}`}>{j.title}</a><div className="soft">{j.company}</div></td>
                <td className="soft hide-s" style={{ maxWidth: 200 }}>{j.locations.slice(0, 2).join("; ") || (j.remote ? "Remote" : "")}{j.locations.length > 2 && ` and ${j.locations.length - 2} more`}</td>
                <td><Score value={j.score} /></td><td><StatusTag status={j.status} /></td>
                <td className="soft hide-s">{PLATFORMS[j.platform] ?? j.platform}</td><td className="soft hide-s" style={{ whiteSpace: "nowrap" }}>{ago(j.posted_at) || "Unknown"}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </div>
      {pages > 1 && <div className="row" style={{ marginTop: 14 }}><button className="btn" disabled={page <= 1} onClick={() => go(page - 1)}>Previous</button><span className="soft">Page {page} of {pages}</span><button className="btn" disabled={page >= pages} onClick={() => go(page + 1)}>Next</button></div>}
    </>
  );
}
