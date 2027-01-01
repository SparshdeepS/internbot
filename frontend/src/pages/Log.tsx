import { Image } from "lucide-react";
import { Fragment, useEffect, useRef, useState } from "react";
import { api, type EventRow } from "../api";
import { clock, when } from "../format";
import { Empty, Loading, Problem } from "../ui";

const day = (iso: string) => new Date(iso).toLocaleDateString("en", { weekday: "long", month: "long", day: "numeric" });

export function LogPage() {
  const [rows, setRows] = useState<EventRow[] | null>(null);
  const [level, setLevel] = useState("");
  const [q, setQ] = useState("");
  const [live, setLive] = useState(true);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const last = useRef(0);
  useEffect(() => {
    let on = true;
    let timer = 0;
    last.current = 0;
    const params = () => new URLSearchParams({ level, q, limit: "300", after: String(last.current) });
    const load = async () => {
      try {
        if (!document.hidden || !last.current) {
          const first = last.current === 0;
          const fresh = await api<EventRow[]>("GET", `/events?${params()}`);
          if (!on) return;
          if (fresh.length) last.current = fresh[0].id;
          if (first || fresh.length) setRows((old) => (first ? fresh : [...fresh, ...(old ?? [])].slice(0, 1000)));
          setError("");
        }
      } catch (e) { if (on) setError((e as Error).message); }
      if (on && live) timer = window.setTimeout(load, 2000);
    };
    const wait = window.setTimeout(load, q ? 250 : 0);
    return () => { on = false; clearTimeout(wait); clearTimeout(timer); };
  }, [level, q, live, attempt]);
  return (
    <>
      <div className="head"><div><h1>Live log</h1><p>Everything the agent does, newest first. Personal details are removed before anything is written here.</p></div></div>
      <div className="filters">
        <input type="search" aria-label="Search the log" placeholder="Search messages" value={q} onChange={(e) => setQ(e.target.value)} />
        <select aria-label="Level" value={level} onChange={(e) => setLevel(e.target.value)}><option value="">All levels</option><option value="warning,error">Warnings and errors</option><option value="error">Errors only</option></select>
        <div className="seg" role="group" aria-label="Updates"><button aria-pressed={live} onClick={() => setLive(true)}>Live</button><button aria-pressed={!live} onClick={() => setLive(false)}>Hold</button></div>
      </div>
      {error && <Problem text={error} retry={() => setAttempt(attempt + 1)} />}
      <div className="panel flush">
        {!rows ? <Loading /> : rows.length === 0 ? <Empty title={q || level ? "No events match" : "Nothing logged yet"}><p>Events appear here as soon as the agent runs.</p></Empty> : (
          <ul className="log" style={{ padding: "8px 0" }}>{rows.map((e, i) => (
            <Fragment key={e.id}>{(i === 0 || day(e.ts) !== day(rows[i - 1].ts)) && <li className="day">{day(e.ts)}</li>}
            <li><span className="dim" title={when(e.ts)}>{clock(e.ts)}</span><span className={e.level === "info" ? "dim" : e.level}>{e.level}</span>
              <span className="msg">{e.internship_id ? <a href={`#/internships/${e.internship_id}`}>{e.message}</a> : e.message}</span>
              {e.screenshot_id ? <a aria-label="Open screenshot" href={`/api/screenshots/${e.screenshot_id}`} target="_blank" rel="noreferrer"><Image size={14} /></a> : <span />}</li></Fragment>
          ))}</ul>
        )}
      </div>
    </>
  );
}
