import { useEffect, useState } from "react";
import { useApi, type Brief, type Status } from "../api";
import { ago, num, PLATFORMS } from "../format";
import { Empty, Loading, Problem, Score, STATUSES, statusName, StatusTag } from "../ui";

export function InternshipsPage({ query }: { query: URLSearchParams }) {
  const [q, setQ] = useState(query.get("q") ?? "");
  const [typed, setTyped] = useState(q);
  const [status, setStatus] = useState(query.get("status") ?? "");
  const [platform, setPlatform] = useState("");
  const [score, setScore] = useState("");
  const [sort, setSort] = useState("newest");
  const [page, setPage] = useState(1);
  const fromUrl = query.get("status") ?? "";
  useEffect(() => { setStatus(fromUrl); setPage(1); }, [fromUrl]);
  useEffect(() => { const t = setTimeout(() => { setQ(typed); setPage(1); }, 250); return () => clearTimeout(t); }, [typed]);
  const params = new URLSearchParams({ q, status, platform, sort, page: String(page) });
  if (score) params.set("min_score", score);
  const { data, error, stale, reload } = useApi<{ total: number; items: Brief[]; platforms: string[] }>(`/internships?${params}`, 8000);
  const pick = (fn: (v: string) => void) => (e: React.ChangeEvent<HTMLSelectElement>) => { fn(e.target.value); setPage(1); };
  const pages = Math.max(1, Math.ceil((data?.total ?? 0) / 50));
  const filtered = !!(q || status || platform || score);
  return (
    <>
      <div className="head"><div><h1>Internships</h1><p>{data ? `${num(data.total)} ${filtered ? "match these filters" : "found so far"}` : "Loading"}</p></div></div>
      <div className="filters">
        <input type="search" aria-label="Search" placeholder="Company, title or location" value={typed} onChange={(e) => setTyped(e.target.value)} />
        <select aria-label="Status" value={status} onChange={pick(setStatus)}><option value="">Any status</option>{STATUSES.map((s: Status) => <option key={s} value={s}>{statusName(s)}</option>)}</select>
        <select aria-label="Platform" value={platform} onChange={pick(setPlatform)}><option value="">Any platform</option>{data?.platforms.map((p) => <option key={p} value={p}>{PLATFORMS[p] ?? p}</option>)}</select>
        <select aria-label="Minimum score" value={score} onChange={pick(setScore)}><option value="">Any score</option>{[90, 80, 70, 55].map((n) => <option key={n} value={n}>Score {n} or more</option>)}</select>
        <select aria-label="Sort by" value={sort} onChange={pick(setSort)}><option value="newest">Newest first</option><option value="score">Best score first</option><option value="updated">Recently changed</option><option value="company">Company A to Z</option></select>
      </div>
      {error && <Problem text={error} retry={reload} />}
      <div className={`panel flush ${stale ? "faded" : ""}`}>
        {!data ? <Loading rows={8} /> : data.items.length === 0 ? (
          <Empty title={filtered ? "Nothing matches these filters" : "No internships yet"}>{filtered ? <p>Clear a filter to see more.</p> : <p>Add a <a href="#/sources">source</a> and start the agent. New listings show up here within a minute.</p>}</Empty>
        ) : (
          <div className="scroll"><table>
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
      {pages > 1 && <div className="row" style={{ marginTop: 14 }}><button className="btn" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button><span className="soft">Page {page} of {pages}</span><button className="btn" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button></div>}
    </>
  );
}
