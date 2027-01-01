import { AlertTriangle, XCircle } from "lucide-react";
import { useMemo, useState } from "react";
import { useApi, type EventRow, type Overview, type ReviewCase } from "../api";
import { Columns, Meter, type Point } from "../charts";
import { ago, clock, compact, num, sentence, usd } from "../format";
import { Empty, Loading, Notice, Problem } from "../ui";

type Props = { data?: Overview; error?: string; reload: () => void };

function bucket(rows: Overview["activity"], key: "discovered" | "submitted", weekly: boolean): Point[] {
  const date = (d: string) => new Date(d + "T12:00");
  const short = (d: string) => date(d).toLocaleDateString("en", { month: "short", day: "numeric" });
  if (!weekly) return rows.map((r) => ({ label: short(r.day), long: date(r.day).toLocaleDateString("en", { weekday: "long", month: "long", day: "numeric" }), value: r[key] }));
  const out: Point[] = [];
  for (let end = rows.length; end > 0; end -= 7) {
    const week = rows.slice(Math.max(0, end - 7), end);
    if (week.length < 7) break;
    out.unshift({ label: short(week[0].day), long: `${short(week[0].day)} to ${short(week[6].day)}`, value: week.reduce((n, r) => n + r[key], 0) });
  }
  return out;
}

const Rate = ({ label, value, base }: { label: string; value: number | null; base: string }) => (
  <div><dt>{label}<span>{base}</span></dt><dd>{value === null ? <span className="dim">No data yet</span> : <b>{value}%</b>}</dd></div>
);

export function OverviewPage({ data: o, error, reload }: Props) {
  const [weekly, setWeekly] = useState(false);
  const review = useApi<ReviewCase[]>("/review", 10000);
  const log = useApi<EventRow[]>("/events?limit=9", 4000);
  const charts = useMemo(() => o && { found: bucket(o.activity, "discovered", weekly), sent: bucket(o.activity, "submitted", weekly) }, [o, weekly]);
  if (!o || !charts) return error ? <Problem text={error} retry={reload} /> : <Loading rows={9} />;
  const t = o.totals;
  const steps: [string, number, string, string?][] = [
    ["Discovered", t.discovered, "#/internships"], ["Eligible", t.eligible, "#/internships?status=eligible"], ["Submitted", t.submitted, "#/internships?status=submitted"],
    ["Interviews", t.interviews, "#/internships?status=interview"], ["Offers", t.offers, "#/internships?status=offer"],
    ["Needs you", t.review, "#/review", t.review ? "hot" : ""], ["Failed", t.failed, "#/internships?status=failed", t.failed ? "err" : ""],
  ];
  const todo = [
    o.setup.profile_missing.length > 0 && <li key="p">Fill in your <a href="#/profile">profile</a>. Still missing: {o.setup.profile_missing.join(", ")}.</li>,
    !o.setup.wanted && <li key="w"><a href="#/profile/preferences">Describe the internships you want</a>. Until you do, every kind counts as a match.</li>,
    o.setup.undecided.length > 0 && <li key="l">Answer these <a href="#/profile/authorization">once for every employer</a>: {o.setup.undecided.join(", ")}.</li>,
    o.setup.sources === 0 && !o.setup.finding && <li key="s">Add at least one <a href="#/sources">source</a> to watch for internships.</li>,
  ].filter(Boolean);
  return (
    <div className="stack">
      <h1>Overview</h1>
      {error && <Problem text={error} retry={reload} />}
      {todo.length > 0 && <Notice tone="calm"><b>Before you start</b><ul>{todo}</ul></Notice>}
      <div className="funnel">
        {steps.map(([label, n, href, tone]) => (
          <a key={label} href={href} className={tone}><b>{compact(n)}</b><span>{tone === "hot" && <AlertTriangle size={13} aria-hidden />}{tone === "err" && <XCircle size={13} aria-hidden />}{label}</span></a>
        ))}
      </div>
      <div className="lead even">
        <section className="panel">
          <div className="top"><h2>Waiting for you</h2>{t.review > 0 && <a href="#/review">Open all {num(t.review)}</a>}</div>
          {!review.data ? <Loading rows={3} /> : review.data.length === 0 ? <p className="dim">Nothing needs you right now. Questions and filled-in forms appear here.</p> : (
            <ul className="rows">{review.data.slice(0, 5).map((r) => (
              <li key={r.id}><a href={`#/review/${r.id}`}><span><b>{r.title}</b><span className="soft">{r.company}</span></span><span className="dim">{sentence(r.status_reason)}<br />{ago(r.status_changed_at)}</span></a></li>
            ))}</ul>
          )}
        </section>
        <section className="panel">
          <div className="top"><h2>Success rates</h2></div>
          <dl className="facts rates">
            <Rate label="Submissions completed" value={o.rates.submission} base="of finished attempts" />
            <Rate label="Employer responded" value={o.rates.response} base="of submitted" />
            <Rate label="Reached interview" value={o.rates.interview} base="of submitted" />
            <Rate label="Received offer" value={o.rates.offer} base="of submitted" />
          </dl>
        </section>
      </div>
      <section className="stack tight">
        <div className="row between">
          <h2>Activity</h2>
          <div className="seg" role="group" aria-label="Group by">
            <button aria-pressed={!weekly} onClick={() => setWeekly(false)}>Daily</button><button aria-pressed={weekly} onClick={() => setWeekly(true)}>Weekly</button>
          </div>
        </div>
        <div className="two">
          <div className="panel"><Columns title="Internships found" unit="found" points={charts.found} color="var(--blue)" /></div>
          <div className="panel"><Columns title="Applications submitted" unit="submitted" points={charts.sent} color="var(--orange)" /></div>
        </div>
      </section>
      <div className="two">
        <section className="panel">
          <div className="top"><h2>AI use this month</h2><span className="soft">{usd(o.ai.cost_usd)} of {usd(o.ai.budget_usd)}</span></div>
          <Meter value={o.ai.cost_usd} max={o.ai.budget_usd} label="AI spending this month" />
          {o.ai.models.length === 0 ? <p className="dim" style={{ marginTop: 14 }}>No model has been called yet.</p> : (
            <div className="scroll" style={{ margin: "12px -14px 0" }}><table><thead><tr><th>Model</th><th className="n">Calls</th><th className="n">Tokens in</th><th className="n">Tokens out</th><th className="n">Cost</th></tr></thead>
              <tbody>{o.ai.models.map((m) => <tr key={m.model}><td>{m.model}</td><td className="n">{num(m.calls)}</td><td className="n">{compact(m.input_tokens)}</td><td className="n">{compact(m.output_tokens)}</td><td className="n">{usd(m.cost_usd)}</td></tr>)}</tbody></table></div>
          )}
          {o.ai.cached > 0 && <p className="dim" style={{ marginTop: 8 }}>{num(o.ai.cached)} more answered from cache.</p>}
        </section>
        <section className="panel">
          <div className="top"><h2>Workers</h2><span className="soft">{num(o.queue.filter((q) => q.state === "queued").reduce((n, q) => n + q.count, 0))} tasks waiting</span></div>
          {o.workers.length === 0 ? <Empty title="No worker is running"><p>Open the start file again, or run <code>internagent serve</code>.</p></Empty> : o.workers.map((w) => (
            <div key={w.id} className="stack tight">
              <p className="soft">Started {ago(w.started_at)}</p>
              {w.tasks.length === 0 ? <p className="dim">Idle. Checks for work every few seconds.</p> : (
                <ul className="list">{w.tasks.map((k, i) => <li key={i}><span>{sentence(k.kind)}{k.label && <> <a href={`#/internships/${k.internship_id}`}>{k.label}</a></>}</span></li>)}</ul>
              )}
            </div>
          ))}
        </section>
      </div>
      <section className="panel">
        <div className="top"><h2>Latest events</h2><a href="#/log">Open live log</a></div>
        {log.data?.length ? <ul className="log brief">{log.data.map((e) => <li key={e.id}><span className="dim">{clock(e.ts)}</span><span className={`msg ${e.level}`}>{e.message}</span></li>)}</ul> : <p className="dim">Nothing has happened yet.</p>}
      </section>
    </div>
  );
}
