import {
  AlertTriangle, Ban, Check, CircleDashed, Clock, HelpCircle, Info, Loader2, Mail, MessageSquare, Search, Send, ThumbsUp, Trophy, X, XCircle, type LucideIcon,
} from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { refreshAll, type Status } from "./api";
import { sentence } from "./format";

// --- feedback ------------------------------------------------------------------------------------
type Toast = { id: number; text: string; bad?: boolean };
const ToastContext = createContext<(text: string, bad?: boolean) => void>(() => {});
export const useToast = () => useContext(ToastContext);

export function Toasts({ children }: { children: ReactNode }) {
  const [list, set] = useState<Toast[]>([]);
  const next = useRef(0);
  const drop = (id: number) => set((l) => l.filter((t) => t.id !== id));
  const add = useCallback((text: string, bad = false) => {
    const id = next.current++;
    set((l) => [...l.slice(-3), { id, text, bad }]);
    setTimeout(() => drop(id), bad ? 9000 : 4000);
  }, []);
  return (
    <ToastContext.Provider value={add}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {list.map((t) => (
          <div key={t.id} className={t.bad ? "toast bad" : "toast"}>
            {t.bad ? <AlertTriangle size={16} aria-hidden /> : <Check size={16} aria-hidden />}
            <span>{t.text}</span>
            <button className="icon" aria-label="Dismiss" onClick={() => drop(t.id)}><X size={14} /></button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

// --- controls ------------------------------------------------------------------------------------
type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & { look?: "primary" | "plain" | "danger" | "quiet"; icon?: LucideIcon; run?: () => Promise<unknown>; done?: string };

/** A button that runs async work, shows it is busy, reports failures, and refreshes the views. */
export function Button({ look = "plain", icon: Icon, run, done, children, onClick, disabled, ...rest }: ButtonProps) {
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  const click = async (e: React.MouseEvent<HTMLButtonElement>) => {
    onClick?.(e);
    if (!run) return;
    setBusy(true);
    try {
      await run();
      if (done) toast(done);
      refreshAll();
    } catch (err) {
      toast((err as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <button type="button" {...rest} className={`btn ${look} ${rest.className ?? ""}`} disabled={disabled || busy} aria-busy={busy} onClick={click}>
      {busy ? <Loader2 size={15} className="spin" aria-hidden /> : Icon && <Icon size={15} aria-hidden />}
      {children}
    </button>
  );
}

export function Field({ label, hint, children, wide }: { label: string; hint?: ReactNode; children: (id: string) => ReactNode; wide?: boolean }) {
  const id = useId();
  return (
    <div className={wide ? "field wide" : "field"}>
      <label htmlFor={id}>{label}</label>
      {children(id)}
      {hint && <p className="hint">{hint}</p>}
    </div>
  );
}

export function Text({ label, value, set, hint, wide, ...rest }: { label: string; value: string; set: (v: string) => void; hint?: ReactNode; wide?: boolean } & Omit<React.InputHTMLAttributes<HTMLInputElement>, "value">) {
  return <Field label={label} hint={hint} wide={wide}>{(id) => <input id={id} {...rest} value={value} onChange={(e) => set(e.target.value)} />}</Field>;
}
export function Num({ label, value, set, hint, ...rest }: { label: string; value: number | null; set: (v: number | null) => void; hint?: ReactNode } & Omit<React.InputHTMLAttributes<HTMLInputElement>, "value">) {
  return (
    <Field label={label} hint={hint}>
      {(id) => <input id={id} type="number" step="any" {...rest} value={value ?? ""} onChange={(e) => set(e.target.value === "" ? null : Number(e.target.value))} />}
    </Field>
  );
}
export function Area({ label, value, set, hint, rows = 4, wide = true }: { label: string; value: string; set: (v: string) => void; hint?: ReactNode; rows?: number; wide?: boolean }) {
  return <Field label={label} hint={hint} wide={wide}>{(id) => <textarea id={id} rows={rows} value={value} onChange={(e) => set(e.target.value)} />}</Field>;
}
export function Select({ label, value, set, options, hint }: { label: string; value: string; set: (v: string) => void; options: [string, string][]; hint?: ReactNode }) {
  return (
    <Field label={label} hint={hint}>
      {(id) => (
        <select id={id} value={value} onChange={(e) => set(e.target.value)}>
          {options.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      )}
    </Field>
  );
}
export function Toggle({ label, value, set, hint }: { label: string; value: boolean; set: (v: boolean) => void; hint?: ReactNode }) {
  const id = useId();
  return (
    <div className="toggle">
      <input id={id} type="checkbox" role="switch" checked={value} onChange={(e) => set(e.target.checked)} />
      <div><label htmlFor={id}>{label}</label>{hint && <p className="hint">{hint}</p>}</div>
    </div>
  );
}
/** Edits a list as one comma- or line-separated text. Keeps what is typed until focus leaves. */
export function List({ label, value, set, hint, lines = false, wide }: { label: string; value: string[]; set: (v: string[]) => void; hint?: ReactNode; lines?: boolean; wide?: boolean }) {
  const sep = lines ? "\n" : ", ";
  const [text, setText] = useState(value.join(sep));
  const sent = useRef(value);
  useEffect(() => {
    if (value !== sent.current) { setText(value.join(sep)); sent.current = value; }
  }, [value, sep]);
  const change = (t: string) => {
    setText(t);
    sent.current = t.split(lines ? "\n" : /[,\n]/).map((x) => x.trim()).filter(Boolean);
    set(sent.current);
  };
  return lines ? <Area label={label} value={text} set={change} hint={hint} rows={Math.max(3, value.length + 1)} /> : <Text label={label} value={text} set={change} hint={hint} wide={wide} />;
}

// --- display -------------------------------------------------------------------------------------
type Tone = "good" | "warn" | "bad" | "busy" | "calm";
const STATUS: Record<Status, [Tone, LucideIcon]> = {
  discovered: ["calm", Search], evaluating: ["busy", Loader2], eligible: ["good", ThumbsUp], queued: ["calm", Clock], preparing: ["busy", Loader2],
  applying: ["busy", Loader2], submitted: ["good", Send], submission_unconfirmed: ["bad", HelpCircle], requires_review: ["warn", AlertTriangle],
  rejected: ["calm", X], failed: ["bad", XCircle], interview: ["good", MessageSquare], assessment: ["good", Mail], offer: ["good", Trophy],
  employer_rejected: ["calm", X], closed: ["calm", Ban],
};
const NAMES: Partial<Record<Status, string>> = { requires_review: "Needs you", submission_unconfirmed: "Unconfirmed", rejected: "Not a match", employer_rejected: "Turned down" };
export const statusName = (s: Status) => NAMES[s] ?? sentence(s);
export const STATUSES = Object.keys(STATUS) as Status[];

export function StatusTag({ status }: { status: Status }) {
  const [tone, Icon] = STATUS[status] ?? ["calm", CircleDashed];
  return <span className={`tag ${tone}`}><Icon size={13} aria-hidden className={tone === "busy" ? "spin" : ""} />{statusName(status)}</span>;
}
export const Score = ({ value }: { value: number | null }) =>
  value === null ? <span className="dim">Not scored</span> : <span className="score"><i style={{ width: `${value}%` }} /><b>{Math.round(value)}</b></span>;

export function Loading({ rows = 5 }: { rows?: number }) {
  return <div className="skeleton" aria-label="Loading" role="status">{Array.from({ length: rows }, (_, i) => <div key={i} style={{ width: `${92 - ((i * 17) % 40)}%` }} />)}</div>;
}
export function Problem({ text, retry }: { text: string; retry: () => void }) {
  return <div className="notice bad"><AlertTriangle size={16} aria-hidden /><span>{text}</span><button className="btn plain" onClick={retry}>Try again</button></div>;
}
export const Empty = ({ title, children }: { title: string; children?: ReactNode }) => <div className="empty"><h3>{title}</h3>{children}</div>;
export const Notice = ({ tone = "warn", children }: { tone?: "warn" | "calm" | "bad"; children: ReactNode }) => (
  <div className={`notice ${tone}`}>{tone === "calm" ? <Info size={16} aria-hidden /> : <AlertTriangle size={16} aria-hidden />}<div>{children}</div></div>
);

/** One settings or profile topic: its name on the left, its fields on the right. */
export const Section = ({ title, text, children }: { title: string; text?: ReactNode; children: ReactNode }) => <section className="section"><header><h2>{title}</h2>{text && <p>{text}</p>}</header><div>{children}</div></section>;

/** Tabs, with the arrow keys moving between them. A count shows how many items wait inside. */
export function Tabs({ value, set, items }: { value: string; set: (v: string) => void; items: [string, string, number?][] }) {
  const bar = useRef<HTMLDivElement>(null);
  useEffect(() => { bar.current?.querySelector("[aria-selected=true]")?.scrollIntoView({ block: "nearest", inline: "nearest" }); }, [value]);
  const move = (e: React.KeyboardEvent) => {
    const step = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    e.preventDefault();
    const next = (items.findIndex(([k]) => k === value) + step + items.length) % items.length;
    set(items[next][0]);
    (bar.current?.children[next] as HTMLElement | undefined)?.focus();
  };
  return (
    <div className="tabs" role="tablist" ref={bar} onKeyDown={move}>
      {items.map(([k, l, n]) => <button key={k} type="button" role="tab" aria-selected={value === k} tabIndex={value === k ? 0 : -1} onClick={() => set(k)}>{l}{!!n && <span className="n-in">{n}</span>}</button>)}
    </div>
  );
}
/** Bar that appears only when there is something to save. */
export function SaveBar({ dirty, save, reset }: { dirty: boolean; save: () => Promise<unknown>; reset: () => void }) {
  useEffect(() => {
    if (!dirty) return;
    const warn = (e: BeforeUnloadEvent) => e.preventDefault();
    window.addEventListener("beforeunload", warn);
    document.body.dataset.unsaved = "1";
    return () => { window.removeEventListener("beforeunload", warn); delete document.body.dataset.unsaved; };
  }, [dirty]);
  if (!dirty) return null;
  return <div className="savebar"><span>You have unsaved changes.</span><button className="btn quiet" onClick={reset}>Discard</button><Button look="primary" run={save} done="Saved">Save changes</Button></div>;
}
