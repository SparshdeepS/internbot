import { ArrowLeft, CheckCircle2, ExternalLink, HelpCircle, XCircle } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useApi, type Detail } from "../api";
import { ago, PLATFORMS, sentence, show, when } from "../format";
import { Loading, Notice, Problem, Score, StatusTag } from "../ui";
import { Actions } from "./Actions";

const MARK = {
  met: <CheckCircle2 size={15} color="var(--good)" aria-label="Met" />, not_met: <XCircle size={15} color="var(--bad)" aria-label="Not met" />,
  unclear: <HelpCircle size={15} color="var(--ink-3)" aria-label="Unclear" />, unknown: <HelpCircle size={15} color="var(--ink-3)" aria-label="Unknown" />,
};
export const SOURCES: Record<string, string> = {
  approved: "Your saved answer", profile: "Your profile", policy: "Your policy", ai: "Written by AI", ai_fallback: "Written by AI", document: "Document", blank: "Left blank",
};
/** Turns a mention such as "another listing (#34)" into a link to that internship. */
export const linked = (text: string): ReactNode => {
  const m = text.match(/^(.*?)another listing \(#(\d+)\)(.*)$/);
  return m ? <>{m[1]}<a href={`#/internships/${m[2]}`}>another listing</a>{m[3]}</> : text;
};
const safe = (url: string) => (/^https?:\/\//.test(url) ? url : undefined);

export function InternshipPage({ id }: { id: number }) {
  const { data: j, error, reload } = useApi<Detail>(`/internships/${id}`, 5000);
  const [shot, setShot] = useState<number | null>(null);
  if (!j) return error ? <Problem text={error} retry={reload} /> : <Loading rows={9} />;
  const ev = j.evaluation, app = j.application;
  const ready = app?.review_items.some((i) => i.category === "approval");
  return (
    <div className="stack">
      <div>
        <a className="back" href={sessionStorage.getItem("internships") ?? "#/internships"}><ArrowLeft size={15} aria-hidden />All internships</a>
        <div className="head" style={{ margin: "8px 0 12px" }}>
          <div><h1>{j.title}</h1><p>{j.company}{j.locations.length > 0 && `, ${j.locations.join("; ")}`}</p></div>
          <a className="btn" href={safe(j.url)} target="_blank" rel="noreferrer noopener"><ExternalLink size={15} aria-hidden />Open posting</a>
        </div>
        <div className="row"><StatusTag status={j.status} />{j.status_reason && <span className="soft">{linked(sentence(j.status_reason))}</span>}</div>
      </div>
      {j.status === "submission_unconfirmed" && <Notice tone="bad">Submit was pressed, but no confirmation was seen. Check your email or the employer's site, then say what happened. The agent will not try again by itself.</Notice>}
      {j.untrusted_flags.length > 0 && <Notice>This posting contains text that tries to give instructions to AI tools. The agent ignored it and needs you to decide.</Notice>}
      {(j.status === "requires_review" && app && !ready && app.review_items.some((i) => i.question)) ? <p><a className="btn primary" href={`#/review/${j.id}`}>Answer open questions</a></p> : <Actions job={j} ready={ready} blocked={app?.review_items.some((i) => ["captcha", "mfa", "account"].includes(i.category))} duplicate={app?.review_items.some((i) => i.category === "duplicate")} />}
      <div className="lead">
        <div className="stack">
          <section className="panel">
            <div className="top"><h2>Match</h2><Score value={j.score} /></div>
            {!ev ? <p className="dim">Not evaluated yet.</p> : <div className="stack">
              {ev.summary && <p>{ev.summary}</p>}
              {ev.rejections?.map((r) => <p key={r}>{sentence(r)}</p>)}
              {ev.caps?.map((c) => <p key={c} className="soft">Score limited: {c}.</p>)}
              {ev.parts && <dl className="facts">{Object.entries(ev.parts).map(([k, p]) => <div key={k}><dt>{sentence(k)}</dt><dd>{Math.round(p.weight * p.value)} of {p.weight} points</dd></div>)}</dl>}
              {!!ev.requirements?.length && <div><h3>Requirements in the posting</h3><ul className="list">{ev.requirements.map((r, i) => <li key={i}><span className="row" style={{ flexWrap: "nowrap", alignItems: "flex-start" }}>{MARK[r.status]}<span>{r.quote}</span></span><span className="dim">{r.mandatory ? "Required" : "Preferred"}</span></li>)}</ul></div>}
              {!!ev.rules?.length && <div><h3>Checks against your profile</h3><ul className="list">{ev.rules.map((c) => <li key={c.name}><span className="row" style={{ flexWrap: "nowrap", alignItems: "flex-start" }}>{MARK[c.status]}<span>{c.detail}</span></span><span className="dim">{sentence(c.name)}</span></li>)}</ul></div>}
            </div>}
          </section>
          {!!app?.answers.length && <section className="panel">
            <div className="top"><h2>{app.submitted_at ? "Answers sent" : "Prepared answers"}</h2></div>
            {app.answers.map((a, i) => <div className="qa" key={i}><span className="soft">{a.section && `${a.section}: `}{a.question}</span><span>{a.text ?? show(a.value)}</span><span className="dim" title={a.detail}>{SOURCES[a.source] ?? a.source}</span></div>)}
          </section>}
          <section className="panel"><div className="top"><h2>Posting</h2></div><div className="posting">{j.description || "The description has not been fetched yet."}</div></section>
        </div>
        <div className="stack">
          <section className="panel"><div className="top"><h2>Details</h2></div><dl className="facts">
            <div><dt>Platform</dt><dd>{PLATFORMS[j.platform] ?? j.platform}</dd></div>
            {j.compensation && <div><dt>Pay</dt><dd>{j.compensation}</dd></div>}
            {j.terms.length > 0 && <div><dt>Term</dt><dd>{j.terms.join(", ")}</dd></div>}
            <div><dt>Posted</dt><dd>{j.posted_at ? when(j.posted_at) : "Unknown"}</dd></div>
            <div><dt>Found</dt><dd>{when(j.discovered_at)}</dd></div>
            <div><dt>Seen on</dt><dd>{[...new Set(j.sources.map((s) => PLATFORMS[s.platform] ?? s.platform))].join(", ") || "Removed source"}</dd></div>
            <div><dt>Form</dt><dd><a href={safe(j.apply_url)} target="_blank" rel="noreferrer noopener">Application page</a></dd></div>
          </dl></section>
          {app && <section className="panel"><div className="top"><h2>Application</h2></div><dl className="facts">
            {app.submitted_at && <div><dt>Submitted</dt><dd>{when(app.submitted_at)}{app.submitted_manually && " by you"}</dd></div>}
            {!!app.confirmation?.text && <div><dt>Confirmation</dt><dd>{String(app.confirmation.text)}</dd></div>}
            <div><dt>Attempts</dt><dd>{app.attempts}</dd></div>
            {app.resume && <div><dt>Résumé version</dt><dd>{app.resume}</dd></div>}
            {app.documents.map((d) => <div key={d.id}><dt>{d.kind === "resume" ? "Résumé file" : sentence(d.kind)}</dt><dd><a href={`/api/documents/${d.id}`} target="_blank" rel="noreferrer">{d.filename}</a></dd></div>)}
            {app.last_error && <div><dt>Last error</dt><dd>{app.last_error}</dd></div>}
          </dl></section>}
          {j.emails.length > 0 && <section className="panel"><div className="top"><h2>Email</h2></div><ul className="list">{j.emails.map((m, i) => <li key={i}><div><b>{sentence(m.category)}</b><p className="soft">{m.subject}</p></div><span className="dim">{ago(m.received_at)}</span></li>)}</ul></section>}
          <section className="panel"><div className="top"><h2>History</h2></div><ul className="timeline">{j.events.map((e) => (
            <li key={e.id}><span className="dim">{when(e.ts)}</span><div className={e.level === "error" ? "tag bad" : ""} style={{ whiteSpace: "normal", display: "block" }}>{e.message}
              {e.screenshot_id && <><br /><button className="link" aria-expanded={shot === e.screenshot_id} onClick={() => setShot(shot === e.screenshot_id ? null : e.screenshot_id)}>{shot === e.screenshot_id ? "Hide screenshot" : "Show screenshot"}</button>{shot === e.screenshot_id && <img className="shot" src={`/api/screenshots/${e.screenshot_id}`} alt="The application page at this step" />}</>}
            </div></li>
          ))}</ul></section>
        </div>
      </div>
    </div>
  );
}
