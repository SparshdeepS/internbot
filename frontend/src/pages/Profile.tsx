import { Plus, Sparkles, Trash2, Upload } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { api, refreshAll, useApi } from "../api";
import { sentence } from "../format";
import { Area, Button, Field, List, Loading, Notice, Num, Problem, SaveBar, Section, Select, Tabs, Text, Toggle, useToast } from "../ui";

interface Education { id: string; school: string; country: string; degree_level: string; degree: string; majors: string[]; minors: string[]; gpa: number | null; gpa_scale: number; start: string | null; graduation: string | null; coursework: string[] }
interface Experience { id: string; company: string; title: string; location: string; start: string | null; end: string | null; bullets: string[]; skills: string[] }
interface Project { id: string; name: string; url: string; bullets: string[]; skills: string[] }
interface Policy { action: "answer" | "decline" | "review"; value: string }
interface Profile {
  personal: { first_name: string; middle_name: string; last_name: string; preferred_name: string; email: string; phone: string; address: Record<"street" | "city" | "state" | "postal_code" | "country", string> };
  links: Record<"linkedin" | "github" | "portfolio" | "other", string>;
  education: Education[]; experience: Experience[]; projects: Project[]; skills: { name: string; years: number | null }[];
  certifications: string[]; awards: string[]; languages: string[];
  preferences: { description: string; role_keywords: string[]; excluded_keywords: string[]; excluded_companies: string[]; locations: string[]; countries: string[]; remote_ok: boolean; willing_to_relocate: boolean | null; terms: string[]; available_from: string | null; available_until: string | null; desired_hourly_rate: string; minimum_hourly_usd: number | null };
  work_authorization: { authorized_countries: string[]; needs_sponsorship_now: boolean | null; needs_sponsorship_future: boolean | null; citizenships: string[]; permanent_resident_of: string[]; has_security_clearance: boolean | null };
  demographics: Record<"gender" | "race" | "hispanic" | "veteran" | "disability" | "pronouns" | "sexual_orientation" | "transgender", string>;
  declarations: Record<"adult" | "criminal_record" | "background_check" | "drug_test" | "restrictive_agreement" | "government_role", boolean | null>;
  policies: Record<string, Policy>; referral_source: string;
}

const suggest = async (text: string) => (await api<{ words: string[] }>("POST", "/profile/title-words", { text })).words;
const uid = () => crypto.randomUUID().slice(0, 8);
const TABS: [string, string][] = [["basics", "Basics"], ["education", "Education"], ["experience", "Experience and projects"], ["skills", "Skills"], ["preferences", "What you want"], ["authorization", "Legal and personal questions"]];
const LEVELS: [string, string][] = [["high_school", "High school"], ["associate", "Associate"], ["bachelor", "Bachelor's"], ["master", "Master's"], ["phd", "PhD"], ["other", "Other"]];
/** The same for every employer, so they are asked once during setup. */
const UPFRONT = ["work_authorization", "sponsorship", "citizenship", "security_clearance", "criminal_history", "legal_declaration", "demographics"];
const POLICIES: [string, string, string][] = [
  ["work_authorization", "Work authorization", "Uses the countries listed above."], ["sponsorship", "Visa sponsorship", "Uses your two sponsorship answers above."],
  ["citizenship", "Citizenship", "Uses your citizenships above."], ["security_clearance", "Security clearance", "Uses your clearance answer above."],
  ["criminal_history", "Criminal history", "Uses your answers above. Questions worded differently still come to you."], ["demographics", "Demographics, disability, veteran status", "Uses the details above. Decline picks “prefer not to say”."],
  ["privacy_consent", "Privacy notices", "Agreeing that the employer may process your application."], ["attestation", "Statements that your answers are true", "Ticks boxes certifying the application is accurate."],
  ["signature", "Typed signatures", "Signs with your full name."], ["legal_declaration", "Legal declarations", "Age, restrictive agreements and government roles, as above. Other terms still come to you."], ["marketing_consent", "Marketing and talent pools", "Extra emails unrelated to this application."],
];

const DEMO_YES_NO: Partial<Record<keyof Profile["demographics"], string>> = { hispanic: "Hispanic or Latino", veteran: "Veteran", disability: "Disability", transgender: "Transgender" };
const DEMO_IDEAS: Partial<Record<keyof Profile["demographics"], string[]>> = {
  gender: ["Female", "Male", "Non-binary"], pronouns: ["She/her", "He/him", "They/them"],
  race: ["American Indian or Alaska Native", "Asian", "Black or African American", "Hispanic or Latino", "Native Hawaiian or Other Pacific Islander", "White", "Two or more races"],
};

const yesNo = (v: boolean | null) => (v === null ? "" : v ? "yes" : "no");
const YesNo = ({ label, value, set, hint }: { label: string; value: boolean | null; set: (v: boolean | null) => void; hint?: string }) =>
  <Select label={label} hint={hint} value={yesNo(value)} set={(v) => set(v === "" ? null : v === "yes")} options={[["", "Not answered"], ["yes", "Yes"], ["no", "No"]]} />;
const DateField = ({ label, value, set, hint }: { label: string; value: string | null; set: (v: string | null) => void; hint?: string }) =>
  <Text label={label} type="date" hint={hint} value={value ?? ""} set={(v) => set(v || null)} />;

/** Repeating entries with add and remove. */
function Entries<T extends { id: string }>({ items, set, blank, name, children }: { items: T[]; set: (v: T[]) => void; blank: () => T; name: string; children: (item: T, patch: (p: Partial<T>) => void) => ReactNode }) {
  return <>
    {items.map((it, i) => (
      <div className="entry" key={it.id}>{children(it, (p) => set(items.map((x, n) => (n === i ? { ...x, ...p } : x))))}
        <div><Button look="quiet" icon={Trash2} onClick={() => set(items.filter((_, n) => n !== i))}>Remove this {name}</Button></div></div>
    ))}
    <div><Button icon={Plus} onClick={() => set([...items, blank()])}>Add {name}</Button></div>
  </>;
}

/** Keep what the applicant wrote; fill only what is still empty. */
function fillEmpty(mine: unknown, found: unknown): unknown {
  if (Array.isArray(mine)) return mine.length ? mine : found;
  if (mine && typeof mine === "object") return Object.fromEntries(Object.entries(mine).map(([k, v]) => [k, k in (found as object) ? fillEmpty(v, (found as Record<string, unknown>)[k]) : v]));
  return mine === "" || mine === null ? found : mine;
}

export function ProfilePage({ tab = "basics" }: { tab?: string }) {
  const { data, error, reload } = useApi<{ profile: Profile; missing: string[]; empty: { tab: string; label: string }[]; undecided: string[] }>("/profile");
  const [p, set] = useState<Profile | null>(null);
  const [saved, setSaved] = useState("");
  const [imported, setImported] = useState(false);
  const file = useRef<HTMLInputElement>(null);
  const toast = useToast();
  const dirty = p !== null && JSON.stringify(p) !== saved;
  useEffect(() => {
    if (data && !dirty) { set(data.profile); setSaved(JSON.stringify(data.profile)); }
    // Only a fresh load may replace the form; edits in progress are never overwritten.
  }, [data]); // eslint-disable-line react-hooks/exhaustive-deps
  if (!p || !data) return error ? <Problem text={error} retry={reload} /> : <Loading rows={9} />;
  const sub = <K extends "personal" | "links" | "preferences" | "work_authorization" | "demographics" | "declarations">(k: K) => (patch: Partial<Profile[K]>) => set({ ...p, [k]: { ...p[k], ...patch } });
  const me = sub("personal"), links = sub("links"), pref = sub("preferences"), auth = sub("work_authorization"), demo = sub("demographics"), declare = sub("declarations");
  const address = (k: keyof Profile["personal"]["address"]) => (v: string) => me({ address: { ...p.personal.address, [k]: v } });
  const policy = (k: string) => p.policies[k] ?? { action: "review", value: "" };
  const setPolicy = (k: string, patch: Partial<Policy>) => set({ ...p, policies: { ...p.policies, [k]: { ...policy(k), ...patch } as Policy } });
  const current = TABS.some(([k]) => k === tab) ? tab : "basics";
  const load = async (f?: File) => {
    if (!f) return;
    const body = new FormData();
    body.append("file", f);
    try {
      const found = await api<Profile>("POST", "/profile/parse", body);
      set(fillEmpty(p, found) as Profile);
      setImported(true);
    } catch (e) { toast((e as Error).message, true); }
    if (file.current) file.current.value = "";
  };
  return (
    <>
      <div className="head">
        <div><h1>Profile</h1><p>The only source of facts for your applications. The agent never adds anything that is not written here.</p></div>
        <input ref={file} type="file" accept="application/pdf" hidden onChange={(e) => load(e.target.files?.[0])} /><Button icon={Upload} onClick={() => file.current?.click()}>Fill from a résumé PDF</Button>
      </div>
      <div className="stack">
        {imported && dirty && <Notice>These details were read from your PDF and only filled empty fields. Check every tab before you save: dates and headings are easy to misread.</Notice>}
        {data.missing.length > 0 && !dirty && <Notice tone="calm">Needed before the agent can start: {data.missing.join(", ")}.</Notice>}
        {!dirty && data.undecided.length > 0 && <Notice>Answer these once and they are used for every employer: {data.undecided.join(", ")}.{current !== "authorization" && <> <a href="#/profile/authorization">Answer them now</a></>}</Notice>}
        {!dirty && data.empty.length > 0 && <Notice tone="calm">Still empty: {data.empty.map((e, i) => <span key={e.label}>{i > 0 && ", "}<a href={`#/profile/${e.tab}`}>{e.label}</a></span>)}. Forms often ask for these, and the agent stops to ask you when one is missing.</Notice>}
      </div>
      <div style={{ height: 16 }} />
      <Tabs value={current} set={(k) => { location.hash = `#/profile/${k}`; }} items={TABS} />
      <ProfileTab key={current}>
        {current === "basics" && <>
          <Section title="Name"><div className="grid">
            <Text label="First name" value={p.personal.first_name} set={(v) => me({ first_name: v })} /><Text label="Middle name" value={p.personal.middle_name} set={(v) => me({ middle_name: v })} />
            <Text label="Last name" value={p.personal.last_name} set={(v) => me({ last_name: v })} /><Text label="Preferred first name" value={p.personal.preferred_name} set={(v) => me({ preferred_name: v })} hint="If different from your first name" />
          </div></Section>
          <Section title="Contact"><div className="grid">
            <Text label="Email" type="email" value={p.personal.email} set={(v) => me({ email: v })} /><Text label="Phone" type="tel" value={p.personal.phone} set={(v) => me({ phone: v })} hint="Include the country code" />
            <Text label="Street" wide value={p.personal.address.street} set={address("street")} /><Text label="City" value={p.personal.address.city} set={address("city")} /><Text label="State or region" value={p.personal.address.state} set={address("state")} />
            <Text label="Postal code" value={p.personal.address.postal_code} set={address("postal_code")} /><Text label="Country" value={p.personal.address.country} set={address("country")} />
          </div></Section>
          <Section title="Links"><div className="grid">
            <Text label="LinkedIn" type="url" value={p.links.linkedin} set={(v) => links({ linkedin: v })} /><Text label="GitHub" type="url" value={p.links.github} set={(v) => links({ github: v })} />
            <Text label="Portfolio" type="url" value={p.links.portfolio} set={(v) => links({ portfolio: v })} /><Text label="Other link" type="url" value={p.links.other} set={(v) => links({ other: v })} />
          </div></Section>
        </>}
        {current === "education" && <Entries name="school" items={p.education} set={(v) => set({ ...p, education: v })} blank={() => ({ id: uid(), school: "", country: "", degree_level: "bachelor", degree: "", majors: [], minors: [], gpa: null, gpa_scale: 4, start: null, graduation: null, coursework: [] })}>
          {(e, ch) => <div className="grid">
            <Text label="School" value={e.school} set={(v) => ch({ school: v })} /><Text label="Country of the school" value={e.country} set={(v) => ch({ country: v })} /><Select label="Level" value={e.degree_level} set={(v) => ch({ degree_level: v })} options={LEVELS} />
            <Text label="Degree name" value={e.degree} set={(v) => ch({ degree: v })} placeholder="Bachelor of Science" /><List label="Majors" value={e.majors} set={(v) => ch({ majors: v })} hint="Separate with commas" /><List label="Minors" value={e.minors} set={(v) => ch({ minors: v })} />
            <DateField label="Started" value={e.start} set={(v) => ch({ start: v })} /><DateField label="Graduation" value={e.graduation} set={(v) => ch({ graduation: v })} hint="Expected date is fine" />
            <Num label="GPA" value={e.gpa} set={(v) => ch({ gpa: v })} /><Num label="GPA scale" value={e.gpa_scale} set={(v) => ch({ gpa_scale: v ?? 4 })} /><List label="Coursework" wide value={e.coursework} set={(v) => ch({ coursework: v })} />
          </div>}
        </Entries>}
        {current === "experience" && <>
          <Section title="Experience" text="One achievement per line. Tailored résumés reuse these lines word for word."><Entries name="position" items={p.experience} set={(v) => set({ ...p, experience: v })} blank={() => ({ id: uid(), company: "", title: "", location: "", start: null, end: null, bullets: [], skills: [] })}>
            {(e, ch) => <div className="grid">
              <Text label="Employer" value={e.company} set={(v) => ch({ company: v })} /><Text label="Title" value={e.title} set={(v) => ch({ title: v })} /><Text label="Location" value={e.location} set={(v) => ch({ location: v })} />
              <DateField label="Started" value={e.start} set={(v) => ch({ start: v })} /><DateField label="Ended" value={e.end} set={(v) => ch({ end: v })} hint="Leave empty if you still work here" />
              <List label="What you did" lines value={e.bullets} set={(v) => ch({ bullets: v })} /><List label="Skills used" wide value={e.skills} set={(v) => ch({ skills: v })} />
            </div>}
          </Entries></Section>
          <Section title="Projects"><Entries name="project" items={p.projects} set={(v) => set({ ...p, projects: v })} blank={() => ({ id: uid(), name: "", url: "", bullets: [], skills: [] })}>
            {(e, ch) => <div className="grid"><Text label="Name" value={e.name} set={(v) => ch({ name: v })} /><Text label="Link" type="url" value={e.url} set={(v) => ch({ url: v })} /><List label="What you built" lines value={e.bullets} set={(v) => ch({ bullets: v })} /><List label="Skills used" wide value={e.skills} set={(v) => ch({ skills: v })} /></div>}
          </Entries></Section>
        </>}
        {current === "skills" && <>
          <Section title="Skills" text="Write years only if you are comfortable stating them. The agent will not estimate them.">
            <Area label="Skills" rows={10} value={p.skills.map((s) => (s.years === null ? s.name : `${s.name}: ${s.years}`)).join("\n")} hint="One per line. Add years after a colon, for example “Python: 3”." set={(t) => set({ ...p, skills: t.split("\n").map((line) => { const m = line.match(/^(.*?):\s*(\d+(?:\.\d+)?)\s*$/); return m ? { name: m[1].trim(), years: Number(m[2]) } : { name: line, years: null }; }) })} />
          </Section>
          <Section title="More"><List label="Languages you speak" value={p.languages} set={(v) => set({ ...p, languages: v })} /><List label="Certifications" lines value={p.certifications} set={(v) => set({ ...p, certifications: v })} /><List label="Awards" lines value={p.awards} set={(v) => set({ ...p, awards: v })} /></Section>
        </>}
        {current === "preferences" && <>
          <Section title="The internships you want" text="Write it the way you would tell a friend. The agent compares every listing with this.">
            <Area label="In your own words" rows={5} value={p.preferences.description} set={(v) => pref({ description: v })} hint="For example: “Backend or data engineering, ideally in healthcare or climate. No sales, no hardware.”" />
            <div className="row"><Button icon={Sparkles} disabled={p.preferences.description.trim().length < 3} run={async () => { const found = await suggest(p.preferences.description); pref({ role_keywords: [...new Set([...p.preferences.role_keywords, ...found])] }); }} done="Title words added below. Remove any that do not fit, then save.">Suggest title words</Button><span className="dim">Fills in the list below. Takes a few seconds.</span></div>
            <List label="Words to look for in job titles" wide value={p.preferences.role_keywords} set={(v) => pref({ role_keywords: v })} hint="Separate with commas. Titles with one of these are checked first. Other roles are never prepared without asking you." />
          </Section>
          <Section title="Leave out" text="Listings that break these are skipped before any AI is used."><div className="grid">
           <List label="Never these words" value={p.preferences.excluded_keywords} set={(v) => pref({ excluded_keywords: v })} />
            <List label="Never these companies" value={p.preferences.excluded_companies} set={(v) => pref({ excluded_companies: v })} /><List label="Terms" value={p.preferences.terms} set={(v) => pref({ terms: v })} hint="For example Summer 2027" />
          </div></Section>
          <Section title="Places"><div className="grid">
            <List label="Countries" value={p.preferences.countries} set={(v) => pref({ countries: v })} hint="Empty means anywhere" /><List label="Cities or states" value={p.preferences.locations} set={(v) => pref({ locations: v })} hint="Empty means anywhere" />
            <YesNo label="Willing to relocate" value={p.preferences.willing_to_relocate} set={(v) => pref({ willing_to_relocate: v })} /></div>
            <Toggle label="Remote roles are fine" value={p.preferences.remote_ok} set={(v) => pref({ remote_ok: v })} />
          </Section>
          <Section title="Availability and pay"><div className="grid">
            <DateField label="Available from" value={p.preferences.available_from} set={(v) => pref({ available_from: v })} /><DateField label="Available until" value={p.preferences.available_until} set={(v) => pref({ available_until: v })} />
            <Text label="Desired hourly rate" value={p.preferences.desired_hourly_rate} set={(v) => pref({ desired_hourly_rate: v })} hint="Entered when a form asks" /><Num label="Lowest hourly pay in USD" value={p.preferences.minimum_hourly_usd} set={(v) => pref({ minimum_hourly_usd: v })} hint="Listings that state less are filtered out" />
            <Text label="How you hear about jobs" value={p.referral_source} set={(v) => set({ ...p, referral_source: v })} hint="For “How did you hear about us?”" />
          </div></Section>
        </>}
        {current === "authorization" && <>
          <Section title="Right to work" text="Facts only. Used only as the rules at the bottom of this page allow."><div className="grid">
            <List label="Countries where you may work" value={p.work_authorization.authorized_countries} set={(v) => auth({ authorized_countries: v })} /><List label="Citizenships" value={p.work_authorization.citizenships} set={(v) => auth({ citizenships: v })} />
            <List label="Permanent resident of" value={p.work_authorization.permanent_resident_of} set={(v) => auth({ permanent_resident_of: v })} /><YesNo label="Need sponsorship now" value={p.work_authorization.needs_sponsorship_now} set={(v) => auth({ needs_sponsorship_now: v })} />
            <YesNo label="Need sponsorship later" value={p.work_authorization.needs_sponsorship_future} set={(v) => auth({ needs_sponsorship_future: v })} /><YesNo label="Hold a security clearance" value={p.work_authorization.has_security_clearance} set={(v) => auth({ has_security_clearance: v })} />
          </div></Section>
          <Section title="Background and legal" text="If you answer yes to one of the “any” questions, the agent asks you each time, because that answer needs an explanation."><div className="grid level">
            <YesNo label="Are you 18 or older?" value={p.declarations.adult} set={(v) => declare({ adult: v })} />
            <YesNo label="Any arrests, convictions or pending charges?" value={p.declarations.criminal_record} set={(v) => declare({ criminal_record: v })} />
            <YesNo label="Would you agree to a background check?" value={p.declarations.background_check} set={(v) => declare({ background_check: v })} />
            <YesNo label="Would you agree to a drug test?" value={p.declarations.drug_test} set={(v) => declare({ drug_test: v })} />
            <YesNo label="Any non-compete, NDA or similar agreement that binds you?" value={p.declarations.restrictive_agreement} set={(v) => declare({ restrictive_agreement: v })} />
            <YesNo label="Any current or past government job or public office?" value={p.declarations.government_role} set={(v) => declare({ government_role: v })} />
          </div></Section>
          <Section title="Demographics" text="Voluntary on almost every form. You can choose “Prefer not to say” for any of them."><div className="grid">
            {(Object.keys(p.demographics) as (keyof Profile["demographics"])[]).map((k) => DEMO_YES_NO[k]
              ? <Select key={k} label={DEMO_YES_NO[k]} value={p.demographics[k].toLowerCase()} set={(v) => demo({ [k]: v })} options={[["", "Not answered"], ["yes", "Yes"], ["no", "No"], ["prefer not to say", "Prefer not to say"]]} />
              : <Field key={k} label={sentence(k)}>{(id) => <><input id={id} list={`${id}-l`} value={p.demographics[k]} onChange={(e) => demo({ [k]: e.target.value })} /><datalist id={`${id}-l`}>{[...(DEMO_IDEAS[k] ?? []), "Prefer not to say"].map((o) => <option key={o} value={o} />)}</datalist></>}</Field>)}
          </div></Section>
          <Section title="How to use these answers" text="AI never answers these questions. Nothing above goes on a form until its rule here says so.">
            {UPFRONT.some((k) => !p.policies[k]) && <div className="row"><Button look="primary" onClick={() => set({ ...p, policies: { ...Object.fromEntries(UPFRONT.map((k) => [k, { action: "answer", value: "" }])), ...p.policies } as Profile["policies"] })}>Use my answers for every employer</Button><span className="dim">Sets each undecided rule to “Answer for me”.</span></div>}
            {POLICIES.map(([k, label, text]) => { const r = policy(k), open = UPFRONT.includes(k) && !p.policies[k]; return (
              <div className="row between" key={k} style={{ alignItems: "flex-start", borderBottom: "1px solid var(--line-0)", paddingBottom: 14 }}>
                <div style={{ flex: "1 1 260px" }}><h3>{label}</h3><p className="hint">{text}</p>
                  {k === "work_authorization" && r.action === "answer" && <div style={{ marginTop: 8 }}><Text label="Visa or status, if a form asks for it" value={r.value} set={(v) => setPolicy(k, { value: v })} hint="Leave empty to be asked" /></div>}</div>
                <select aria-label={`Rule for ${label}`} style={{ width: 200 }} value={open ? "" : r.action} onChange={(e) => setPolicy(k, { action: e.target.value as Policy["action"] })}>{open && <option value="" disabled>Not decided yet</option>}<option value="review">Ask me every time</option><option value="answer">Answer for me</option><option value="decline">Decline or leave blank</option></select>
              </div>); })}
          </Section>
        </>}
      </ProfileTab>
      <SaveBar dirty={dirty} reset={() => { set(JSON.parse(saved)); setImported(false); }} save={async () => {
        const clean = { ...p, skills: p.skills.map((s) => ({ ...s, name: s.name.trim() })).filter((s) => s.name) };
        // Without title words every listing waits in one long line, so they are worked out from the description.
        if (clean.preferences.description.trim().length > 2 && clean.preferences.role_keywords.length === 0) {
          try { clean.preferences = { ...clean.preferences, role_keywords: await suggest(clean.preferences.description) }; } catch { /* the description still counts */ }
        }
        await api("PUT", "/profile", clean);
        set(clean); setSaved(JSON.stringify(clean)); setImported(false); refreshAll();
      }} />
    </>
  );
}
const ProfileTab = ({ children }: { children: ReactNode }) => <div className="stack">{children}</div>;
