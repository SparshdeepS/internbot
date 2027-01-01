import { useEffect, useState } from "react";
import { api, refreshAll, useApi } from "../api";
import { PLATFORMS } from "../format";
import { Button, List, Loading, Notice, Num, Problem, SaveBar, Section, Select, Tabs, Text, Toggle } from "../ui";

interface Provider { kind: string; model: string; base_url: string | null; input_cost_per_mtok: number; output_cost_per_mtok: number; context_tokens: number; timeout_seconds: number }
interface Config {
  mode: string; agent_state: string;
  matching: { auto_apply_threshold: number; review_threshold: number; max_age_days: number; min_ai_confidence: number };
  discovery: { interval_minutes: number; respect_robots: boolean; title_keywords: string[]; max_new_per_run: number };
  submission: { daily_limit: number; concurrency: number; min_seconds_between: number; allow_account_creation: boolean; tailor_resume: boolean; review_generated_text: boolean; cover_letter: string; headless: boolean; assist_timeout_minutes: number };
  platforms: Record<string, { submit: string; requests_per_minute: number }>;
  ai: { primary: Provider; fallback: Provider | null; monthly_budget_usd: number; max_retries: number };
  mail: { provider: string; client_id: string; sync_minutes: number };
  retention: { events_days: number; screenshots_days: number; rejected_days: number; backup_keep: number; backup_hours: number };
}
type Data = { config: Config; secrets: Record<string, boolean>; accounts: { host: string; username: string }[] };
const KINDS: [string, string][] = [["ollama", "Ollama (local or remote)"], ["openai_compatible", "OpenAI-compatible server"], ["anthropic", "Claude API"]];
const CLAUDE: Provider = { kind: "anthropic", model: "claude-opus-5-6", base_url: null, input_cost_per_mtok: 4, output_cost_per_mtok: 20, context_tokens: 200000, timeout_seconds: 180 };
const SITES = ["greenhouse", "lever", "ashby", "smartrecruiters", "workday", "generic"];
const TABS: [string, string][] = [["agent", "Applying"], ["match", "Finding and matching"], ["ai", "AI models"], ["mail", "Email"], ["data", "Stored data"]];
const MAIL: Record<string, string> = { connected: "Mailbox connected.", failed: "The mailbox could not be connected. Start again.", declined: "Access was declined, so nothing was connected." };


function Secret({ name, label, present }: { name: string; label: string; present: boolean }) {
  const [v, set] = useState("");
  return (
    <div className="row" style={{ alignItems: "flex-end" }}>
      <div style={{ flex: "1 1 240px" }}><Text label={label} type="password" autoComplete="off" value={v} set={set} placeholder={present ? "Stored. Type to replace." : "Not set"} /></div>
      <Button disabled={!v} run={async () => { await api("PUT", `/secrets/${name}`, { value: v }); set(""); }} done="Stored encrypted">Store</Button>
      {present && <Button look="quiet" run={() => api("PUT", `/secrets/${name}`, { value: "" })} done="Removed">Remove</Button>}
    </div>
  );
}
function Model({ p, set, which, present, dirty }: { p: Provider; set: (v: Provider) => void; which: "primary" | "fallback"; present: boolean; dirty: boolean }) {
  const [test, setTest] = useState<{ ok: boolean; detail: string } | null>(null);
  const ch = (v: Partial<Provider>) => set({ ...p, ...v });
  return <>
    <div className="grid">
      <Select label="Type" value={p.kind} options={KINDS} set={(k) => set(k === "anthropic" ? CLAUDE : { ...p, kind: k, base_url: p.base_url ?? "http://localhost:11434", input_cost_per_mtok: 0, output_cost_per_mtok: 0 })} />
      <Text label="Model" value={p.model} set={(v) => ch({ model: v })} />
      {p.kind !== "anthropic" && <Text label="Server address" value={p.base_url ?? ""} set={(v) => ch({ base_url: v || null })} hint={p.kind === "openai_compatible" ? "Including /v1" : undefined} />}
      <Num label="Context size (tokens)" value={p.context_tokens} set={(v) => ch({ context_tokens: v ?? 8192 })} /><Num label="Timeout (seconds)" value={p.timeout_seconds} set={(v) => ch({ timeout_seconds: v ?? 180 })} />
      {p.kind !== "ollama" && <><Num label="USD per million tokens in" value={p.input_cost_per_mtok} set={(v) => ch({ input_cost_per_mtok: v ?? 0 })} /><Num label="USD per million tokens out" value={p.output_cost_per_mtok} set={(v) => ch({ output_cost_per_mtok: v ?? 0 })} /></>}
    </div>
    {p.kind !== "ollama" && <Secret name={`ai_${which}_key`} label="API key" present={present} />}
    <div className="row"><Button disabled={dirty} title={dirty ? "Save first" : undefined} run={async () => setTest(await api("POST", `/ai/test?which=${which}`))}>Test connection</Button>{test && <span style={{ color: test.ok ? "var(--good)" : "var(--bad)" }}>{test.detail}</span>}</div>
  </>;
}

export function SettingsPage({ query, real }: { query: URLSearchParams; real: boolean }) {
  const { data, error, reload } = useApi<Data>("/config");
  const [c, set] = useState<Config | null>(null);
  const [saved, setSaved] = useState("");
  const [tab, setTab] = useState(query.has("mail") ? "mail" : "agent");
  const dirty = c !== null && JSON.stringify(c) !== saved;
  useEffect(() => { if (data && !dirty) { set(data.config); setSaved(JSON.stringify(data.config)); } }, [data]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!c || !data) return error ? <Problem text={error} retry={reload} /> : <Loading rows={9} />;
  const sub = <K extends "matching" | "discovery" | "submission" | "ai" | "mail" | "retention">(k: K) => (v: Partial<Config[K]>) => set({ ...c, [k]: { ...c[k], ...v } });
  const match = sub("matching"), disc = sub("discovery"), subm = sub("submission"), ai = sub("ai"), mail = sub("mail"), keep = sub("retention");
  const site = (k: string) => c.platforms[k] ?? { submit: "review", requests_per_minute: 20 };
  const note = query.get("mail");
  return (
    <div className="stack">
      <div className="head" style={{ marginBottom: 0 }}><div><h1>Settings</h1><p>It starts careful: discovery only, and every platform set to ask you first.</p></div></div>
      {note && MAIL[note] && <Notice tone={note === "connected" ? "calm" : "bad"}>{MAIL[note]}</Notice>}
      <div>
      <Tabs value={tab} set={setTab} items={TABS} />
      <div className="stack">
      {tab === "agent" && <>
      {!real && <Notice tone="calm">Fill only: the agent fills in forms and you press submit yourself with “Finish it with me”. To let it submit as well, set <code>INTERNAGENT_ALLOW_REAL_SUBMISSIONS=true</code> in <code>.env</code> and restart. This cannot be changed from the browser.</Notice>}
      <Section title="What the agent may do">
        <div className="choices">{[["discovery", "Discovery only", "Finds and scores internships. Never opens an application."], ["prepare", "Prepare, then ask", "Opens the employer's form, enters your details, uploads your résumé, and waits for your approval before submitting. Some sites save what is entered before it is submitted."], ["autonomous", "Autonomous", "Submits by itself on platforms you allow below, within your limits."]].map(([v, l, t]) => (
          <label key={v}><input type="radio" name="mode" checked={c.mode === v} onChange={() => set({ ...c, mode: v })} /><span><b style={{ fontWeight: 560 }}>{l}</b><br /><span className="dim">{t}</span></span></label>))}</div>
      </Section>
      <Section title="Submitting" text="Limits apply to everything the agent sends by itself."><div className="grid">
        <Num label="Most applications per day" value={c.submission.daily_limit} min={0} set={(v) => subm({ daily_limit: v ?? 0 })} /><Num label="Seconds between submissions" value={c.submission.min_seconds_between} min={0} set={(v) => subm({ min_seconds_between: v ?? 0 })} />
        <Num label="Applications at the same time" value={c.submission.concurrency} min={1} max={5} set={(v) => subm({ concurrency: v ?? 1 })} /><Num label="Minutes to finish it with me" value={c.submission.assist_timeout_minutes} min={1} set={(v) => subm({ assist_timeout_minutes: v ?? 20 })} />
        <Select label="Cover letters" value={c.submission.cover_letter} set={(v) => subm({ cover_letter: v })} options={[["required", "Only when required"], ["always", "Whenever possible"], ["never", "Never"]]} /></div>
        <Toggle label="Let me check every AI answer before it is sent" value={c.submission.review_generated_text} set={(v) => subm({ review_generated_text: v })} hint="Recommended. Automatic checks catch invented facts, but not every awkward or overstated sentence." />
        <Toggle label="Reorder my résumé for each role" value={c.submission.tailor_resume} set={(v) => subm({ tailor_resume: v })} hint="Builds a PDF from your profile with the most relevant lines first. Never rewrites them." />
        <Toggle label="Create accounts on portals that require one" value={c.submission.allow_account_creation} set={(v) => subm({ allow_account_creation: v })} hint="Uses your email and a random password, stored encrypted." />
        <Toggle label="Hide the browser while the agent works" value={c.submission.headless} set={(v) => subm({ headless: v })} />
      </Section>
      <Section title="Platforms" text="Allow automatic submission only where you have checked that the platform's terms permit it. Most real forms also use CAPTCHAs, which always come to you.">
        {SITES.map((k) => <div key={k} className="row between"><b style={{ fontWeight: 540, minWidth: 130 }}>{PLATFORMS[k]}</b><span className="row"><select aria-label={`Submission on ${PLATFORMS[k]}`} style={{ width: 210 }} value={site(k).submit} onChange={(e) => set({ ...c, platforms: { ...c.platforms, [k]: { ...site(k), submit: e.target.value } } })}><option value="review">Ask me first</option><option value="auto">Submit automatically</option></select><input aria-label={`Requests per minute to ${PLATFORMS[k]}`} type="number" min={1} max={120} style={{ width: 76 }} value={site(k).requests_per_minute} onChange={(e) => set({ ...c, platforms: { ...c.platforms, [k]: { ...site(k), requests_per_minute: Number(e.target.value) } } })} /><span className="dim">requests a minute</span></span></div>)}
      </Section>
      </>}
      {tab === "match" && <>
      <Section title="Matching" text="Scores run from 0 to 100."><div className="grid">
        <Num label="Apply at or above" value={c.matching.auto_apply_threshold} min={0} max={100} set={(v) => match({ auto_apply_threshold: v ?? 80 })} /><Num label="Ask me at or above" value={c.matching.review_threshold} min={0} max={100} set={(v) => match({ review_threshold: v ?? 55 })} hint="Lower scores are skipped" />
        <Num label="Ignore listings older than (days)" value={c.matching.max_age_days} min={1} set={(v) => match({ max_age_days: v ?? 60 })} /><Num label="Lowest AI confidence" value={c.matching.min_ai_confidence} min={0} max={1} set={(v) => match({ min_ai_confidence: v ?? 0.6 })} hint="From 0 to 1. Below this, you decide." />
      </div></Section>
      <Section title="Discovery schedule"><div className="grid">
        <Num label="Check sources every (minutes)" value={c.discovery.interval_minutes} min={5} set={(v) => disc({ interval_minutes: v ?? 60 })} /><Num label="Most new listings per check" value={c.discovery.max_new_per_run} min={1} set={(v) => disc({ max_new_per_run: v ?? 500 })} />
        <List label="Words that mark an internship" value={c.discovery.title_keywords} set={(v) => disc({ title_keywords: v })} /></div>
        <Toggle label="Obey robots.txt on career pages" value={c.discovery.respect_robots} set={(v) => disc({ respect_robots: v })} />
      </Section>
      </>}
      {tab === "ai" && <>
      <Section title="Main AI model" text="Does nearly all the work. A local model costs nothing and keeps your data on your computer."><Model which="primary" p={c.ai.primary} set={(primary) => ai({ primary })} present={data.secrets.ai_primary_key} dirty={dirty} /></Section>
      <Section title="Fallback AI model" text="Used only when the main model fails or is unsure. Your facts are sent to that provider, without contact details.">
        <Toggle label="Use a fallback model" value={!!c.ai.fallback} set={(on) => ai({ fallback: on ? CLAUDE : null })} />
        {c.ai.fallback && <Model which="fallback" p={c.ai.fallback} set={(fallback) => ai({ fallback })} present={data.secrets.ai_fallback_key} dirty={dirty} />}
        <div className="grid"><Num label="Monthly AI budget (USD)" value={c.ai.monthly_budget_usd} min={0} set={(v) => ai({ monthly_budget_usd: v ?? 0 })} hint="Paid models stop at this amount" /><Num label="Retries after an invalid answer" value={c.ai.max_retries} min={0} max={5} set={(v) => ai({ max_retries: v ?? 2 })} /></div>
      </Section>
      </>}
      {tab === "mail" && <Section title="Email tracking" text="Optional. Reads recruiting emails to spot confirmations, tests, interviews and decisions. Read-only, and message bodies are not stored.">
        <div className="grid"><Select label="Mailbox" value={c.mail.provider} set={(v) => mail({ provider: v })} options={[["none", "Off"], ["gmail", "Gmail"], ["outlook", "Outlook"]]} />
          {c.mail.provider !== "none" && <><Text label="OAuth client ID" value={c.mail.client_id} set={(v) => mail({ client_id: v })} hint="From your own Google Cloud or Azure app. The README has the steps." /><Num label="Check every (minutes)" value={c.mail.sync_minutes} min={5} set={(v) => mail({ sync_minutes: v ?? 30 })} /></>}</div>
        {c.mail.provider !== "none" && <><Secret name="mail_client_secret" label="OAuth client secret" present={data.secrets.mail_client_secret} />
          <div className="row">{data.secrets.mail_tokens ? <><span>Connected.</span><Button run={() => api("POST", "/mail/sync")} done="Checking mail">Check now</Button><Button look="quiet" run={() => api("POST", "/mail/disconnect")} done="Disconnected">Disconnect</Button></> : <Button disabled={dirty || !c.mail.client_id} title={dirty ? "Save first" : undefined} run={async () => { location.href = (await api<{ url: string }>("POST", "/mail/connect")).url; }}>Connect mailbox</Button>}</div></>}
      </Section>}
      {tab === "data" && <Section title="Stored data"><div className="grid">
        <Num label="Keep the log (days)" value={c.retention.events_days} min={1} set={(v) => keep({ events_days: v ?? 90 })} /><Num label="Keep screenshots (days)" value={c.retention.screenshots_days} min={1} set={(v) => keep({ screenshots_days: v ?? 30 })} />
        <Num label="Keep details of skipped listings (days)" value={c.retention.rejected_days} min={7} set={(v) => keep({ rejected_days: v ?? 120 })} /><Num label="Back up every (hours)" value={c.retention.backup_hours} min={1} set={(v) => keep({ backup_hours: v ?? 24 })} /><Num label="Backups to keep" value={c.retention.backup_keep} min={1} set={(v) => keep({ backup_keep: v ?? 7 })} /></div>
        {data.accounts.length > 0 && <div><h3>Portal accounts</h3><ul className="list">{data.accounts.map((a) => <li key={a.host}><div>{a.host}<p className="dim">{a.username}</p></div><Button look="quiet" run={async () => { if (confirm(`Forget the saved login for ${a.host}? The account itself stays.`)) await api("DELETE", `/accounts/${a.host}`); }}>Forget</Button></li>)}</ul></div>}
      </Section>}
      </div>
      </div>
      <SaveBar dirty={dirty} reset={() => set(JSON.parse(saved))} save={async () => { await api("PUT", "/config", c); setSaved(JSON.stringify(c)); refreshAll(); }} />
    </div>
  );
}
