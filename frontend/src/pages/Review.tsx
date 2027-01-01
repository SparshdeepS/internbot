import { useEffect, useMemo, useState, type ReactNode } from "react";
import { api, useApi, type ReviewCase, type ReviewItem } from "../api";
import { ago, sentence, show } from "../format";
import { Area, Button, Empty, Field, Loading, Notice, Problem, StatusTag, Tabs } from "../ui";
import { Actions } from "./Actions";
import { SOURCES } from "./Internship";

export function ReviewPage({ selected, count, maybeCount }: { selected: number | null; count: number; maybeCount: number }) {
  const [tab, setTab] = useState("apps");
  const maybe = tab === "maybe";
  const { data, error, reload } = useApi<ReviewCase[]>(maybe ? "/review?maybe=true" : "/review", 6000);
  if (!data) return error ? <Problem text={error} retry={reload} /> : <Loading rows={8} />;
  const current = data.find((c) => c.id === selected) ?? data[0];
  return (
    <>
      <div className="head"><div><h1>Needs you</h1><p>The agent stopped here because it will not guess. Answers you save are reused, so each question should come up once.</p></div></div>
      <Tabs value={tab} set={setTab} items={[["apps", "Applications", count], ["maybe", "Possible matches", maybeCount]]} />
      {error && <Problem text={error} retry={reload} />}
      {!current ? <div className="panel">{maybe ? <Empty title="No uncertain matches"><p>Roles that fit only partly, or that the agent could not read, appear here. Prepare the ones you like.</p></Empty> : <Empty title="You are all caught up"><p>Questions, CAPTCHAs and filled-in forms appear here when the agent needs you.</p></Empty>}</div> : (
        <div className="review">
          <div className="panel flush cases">{data.map((c) => (
            <button key={c.id} aria-current={c.id === current.id} onClick={() => { location.hash = `#/review/${c.id}`; }}><b>{c.title}</b><span>{c.company}</span>{c.status === "submission_unconfirmed" ? <StatusTag status={c.status} /> : <span className="dim clip">{sentence(c.status_reason)}</span>}</button>
          ))}</div>
          <Case key={`${current.id}-${current.status_changed_at}`} job={current} />
        </div>
      )}
    </>
  );
}

/** Turns a mention such as "(#34)" into a link to that internship. */
const linked = (text: string): ReactNode => {
  const m = text.match(/^(.*?)another listing \(#(\d+)\)(.*)$/);
  return m ? <>{m[1]}<a href={`#/internships/${m[2]}`}>another listing</a>{m[3]}</> : text;
};
const starting = (i: ReviewItem): unknown => i.suggestion ?? (i.kind === "checkbox_group" ? [] : i.kind === "checkbox" ? undefined : "");
const filled = (v: unknown) => v !== undefined && v !== "" && !(Array.isArray(v) && v.length === 0);

function Case({ job }: { job: ReviewCase }) {
  const app = job.application;
  const items = app?.review_items ?? [];
  const questions = useMemo(() => items.filter((i) => i.question), [items]);
  const notes = items.filter((i) => !i.question);
  const [values, setValues] = useState<Record<string, unknown>>({});
  const [always, setAlways] = useState<Record<string, boolean>>({});
  useEffect(() => setValues((old) => Object.fromEntries(questions.map((i) => [i.question, old[i.question] ?? starting(i)]))), [questions]);
  const ready = notes.some((n) => n.category === "approval");
  const open = questions.filter((i) => i.required && !filled(values[i.question]));
  const send = () => api("POST", `/internships/${job.id}/answers`, {
    answers: questions.filter((i) => filled(values[i.question])).map((i) => ({ question: i.question, value: values[i.question], scope: always[i.question] ? "always" : "company" })),
  });
  return (
    <div className="panel stack">
      <div className="row between"><div><h2>{job.title}</h2><p className="soft">{job.company}{job.locations.length > 0 && `, ${job.locations.slice(0, 2).join("; ")}`}. Stopped {ago(job.status_changed_at)}.</p></div><a href={`#/internships/${job.id}`}>Full details</a></div>
      {questions.length === 0 && job.status !== "submission_unconfirmed" && !notes.some((n) => n.category !== "approval") && <p>{sentence(job.status_reason || "The agent needs a decision.")}</p>}
      {job.status === "submission_unconfirmed" && <Notice tone="bad">Submit was pressed, but the site showed no confirmation. Check your email or the employer's site first. The agent will not try again by itself.</Notice>}
      {notes.filter((n) => n.category !== "approval").map((n, i) => <Notice key={i}>{linked(sentence(n.reason))}.{HELP[n.category] && ` ${HELP[n.category]}`}</Notice>)}
      {questions.length > 0 && job.status === "requires_review" ? (
        <form onSubmit={(e) => e.preventDefault()}>
          {questions.map((i) => (
            <div className="ask" key={i.question}>
              <Ask item={i} value={values[i.question]} set={(v) => setValues({ ...values, [i.question]: v })} />
              <label className="row" style={{ fontWeight: 400, color: "var(--ink-2)", flexWrap: "nowrap", alignItems: "flex-start" }}><input type="checkbox" checked={!!always[i.question]} onChange={(e) => setAlways({ ...always, [i.question]: e.target.checked })} />Use this answer for every employer</label>
            </div>
          ))}
          <div className="row" style={{ marginTop: 8 }}>
            <Button look="primary" disabled={open.length > 0} run={send} done="Saved. The application continues.">Save answers and continue</Button>
            {open.length > 0 && <span className="dim">{open.length} still to answer</span>}
          </div>
        </form>
      ) : null}
      {ready && app && <div><h3>What will be sent</h3>{app.answers.map((a, i) => <div className="qa" key={i}><span className="soft">{a.section && `${a.section}: `}{a.question}</span><span>{a.text ?? show(a.value)}</span><span className="dim">{SOURCES[a.source] ?? a.source}</span></div>)}
        {app.documents.length > 0 && <p style={{ marginTop: 10 }}>Attached: {app.documents.map((d, i) => <span key={d.id}>{i > 0 && ", "}<a href={`/api/documents/${d.id}`} target="_blank" rel="noreferrer">{d.filename}</a></span>)}</p>}</div>}
      <div className="decide"><Actions job={job} ready={ready} asking={questions.length > 0} blocked={notes.some((n) => ["captcha", "mfa", "account"].includes(n.category))} duplicate={notes.some((n) => n.category === "duplicate")} /></div>
    </div>
  );
}

const HELP: Record<string, string> = {
  captcha: "The agent never solves CAPTCHAs. Choose “Finish it with me” to complete it in a browser window.",
  mfa: "Choose “Finish it with me” and enter the code yourself.",
  account: "You can allow account creation in Settings, or finish it together.",
  access: "The site does not allow automated visits. Apply by hand, then mark it as done.",
  duplicate: "If it is a different role, apply by hand and choose “I already applied”.",
  document: "Add the missing file under Documents, then prepare it again.",
  blocked: "See Settings for what is allowed.",
};

function Ask({ item: i, value, set }: { item: ReviewItem; value: unknown; set: (v: unknown) => void }) {
  const policy = i.reason.includes("policy") ? <> You can decide this once under <a href="#/profile/authorization">Profile</a>.</> : null;
  const hint = <>{sentence(i.reason)}{i.required ? "." : " (optional)."}{policy}</>;
  const label = i.question;
  if (i.kind === "checkbox_group") {
    const list = (value as string[]) ?? [];
    return <fieldset style={{ border: 0, padding: 0, margin: 0 }}><legend style={{ padding: 0, fontWeight: 540 }}>{label}</legend><p className="hint">{hint}</p><div className="choices" style={{ marginTop: 8 }}>{i.options.map((o) => <label key={o}><input type="checkbox" checked={list.includes(o)} onChange={(e) => set(e.target.checked ? [...list, o] : list.filter((x) => x !== o))} />{o}</label>)}</div></fieldset>;
  }
  if (i.kind === "checkbox" || (i.options.length > 0 && i.options.length <= 6)) {
    const opts: [string, unknown][] = i.kind === "checkbox" ? [["Tick the box", true], ["Leave it empty", false]] : i.options.map((o) => [o, o]);
    return <fieldset style={{ border: 0, padding: 0, margin: 0 }}><legend style={{ padding: 0, fontWeight: 540 }}>{label}</legend><p className="hint">{hint}</p><div className="choices" style={{ marginTop: 8 }}>{opts.map(([l, v]) => <label key={l}><input type="radio" name={label} checked={value === v} onChange={() => set(v)} />{l}</label>)}</div></fieldset>;
  }
  if (i.options.length > 0) return <Field label={label} hint={hint}>{(id) => <select id={id} value={String(value ?? "")} onChange={(e) => set(e.target.value)}><option value="">Choose</option>{i.options.map((o) => <option key={o}>{o}</option>)}</select>}</Field>;
  if (i.kind === "textarea" || i.category === "generated") return <Area label={label} hint={hint} rows={i.reason.includes("cover letter") ? 16 : 6} value={String(value ?? "")} set={set} />;
  return <Field label={label} hint={hint}>{(id) => <input id={id} type={i.kind === "date" || i.kind === "month" ? i.kind : "text"} value={String(value ?? "")} onChange={(e) => set(e.target.value)} />}</Field>;
}
