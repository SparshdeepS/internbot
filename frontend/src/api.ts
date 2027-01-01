import { useCallback, useEffect, useRef, useState } from "react";

export type Status =
  | "discovered" | "evaluating" | "eligible" | "queued" | "preparing" | "applying" | "submitted"
  | "submission_unconfirmed" | "requires_review" | "rejected" | "failed" | "interview" | "assessment"
  | "offer" | "employer_rejected" | "closed";

export interface Brief {
  id: number; company: string; title: string; locations: string[]; remote: boolean; platform: string; status: Status;
  status_reason: string; score: number | null; compensation: string | null; terms: string[]; posted_at: string | null;
  discovered_at: string; status_changed_at: string; can_submit: boolean;
}
export interface ReviewItem {
  reason: string; category: string; question: string; kind: string; options: string[]; required: boolean; suggestion: unknown;
}
export interface AnswerRecord {
  key: string; question: string; section: string; kind: string; value: unknown; source: string; detail: string; confidence: number; text?: string;
}
export interface Application {
  attempts: number; answers: AnswerRecord[]; review_items: ReviewItem[]; confirmation: Record<string, unknown> | null;
  last_error: string | null; approved: boolean; created_at: string; submit_started_at: string | null; submitted_at: string | null;
  submitted_manually: boolean; resume: string | null; documents: { id: number; kind: string; filename: string; sha256: string }[];
}
export interface EventRow {
  id: number; ts: string; level: string; kind: string; message: string; internship_id: number | null; screenshot_id: number | null;
}
export interface Check { name: string; status: "met" | "not_met" | "unknown"; detail: string }
export interface Evaluation {
  score?: number; parts?: Record<string, { weight: number; value: number }>; summary?: string; caps?: string[]; confidence?: number; model?: string;
  requirements?: { quote: string; mandatory: boolean; status: "met" | "not_met" | "unclear"; fact_ids: string[] }[];
  skill_hits?: string[]; rules?: Check[]; rejections?: string[];
}
export interface Detail extends Brief {
  url: string; apply_url: string; description: string; evaluation: Evaluation | null; untrusted_flags: string[]; application: Application | null;
  sources: { platform: string; token: string; url: string }[]; events: EventRow[];
  emails: { received_at: string | null; sender: string; subject: string; category: string }[];
}
export type ReviewCase = Brief & { application: Application | null };
export interface Overview {
  mode: string; agent_state: "running" | "paused" | "stopped"; real_submissions: boolean;
  totals: { discovered: number; eligible: number; submitted: number; review: number; maybe: number; failed: number; interviews: number; offers: number };
  by_status: Partial<Record<Status, number>>;
  rates: { submission: number | null; response: number | null; interview: number | null; offer: number | null };
  activity: { day: string; discovered: number; submitted: number }[];
  today: { submitted: number; limit: number };
  ai: { budget_usd: number; cost_usd: number; cached: number; models: { model: string; calls: number; input_tokens: number; output_tokens: number; cost_usd: number }[] };
  workers: { id: string; started_at: string; tasks: { kind: string; label: string; internship_id?: number }[] }[];
  queue: { kind: string; state: string; count: number }[];
  setup: { profile_missing: string[]; undecided: string[]; wanted: boolean; finding: boolean; sources: number };
}
export interface Source {
  id: number; platform: string; token: string; company: string; enabled: boolean; watchlisted: boolean; interval_minutes: number | null;
  last_run_at: string | null; last_success_at: string | null; last_error: string | null; listings: number;
}

export interface Employers {
  enabled: boolean; total: number; active: number; checked: number; internships: number; interval_hours: number;
  items: Omit<Source, "interval_minutes" | "last_success_at">[];
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

function explain(status: number, body: unknown): string {
  const detail = (body as { detail?: unknown })?.detail;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) return detail.map((d) => `${(d.loc ?? []).slice(1).join(" › ")}: ${d.msg}`).join("; ");
  return status >= 500 ? "The server hit an error. Check its log." : `The request failed (${status}).`;
}

export async function api<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  const form = body instanceof FormData;
  let resp: Response;
  try {
    resp = await fetch(`/api${path}`, {
      method,
      headers: { "X-Internagent": "1", ...(body !== undefined && !form ? { "Content-Type": "application/json" } : {}) },
      body: body === undefined ? undefined : form ? body : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "The agent's server is not answering. Is it still running?");
  }
  const data = resp.status === 204 ? undefined : await resp.json().catch(() => undefined);
  if (!resp.ok) {
    if (resp.status === 401 && path !== "/login") window.dispatchEvent(new Event("signed-out"));
    throw new ApiError(resp.status, explain(resp.status, data));
  }
  return data as T;
}

/** Tell every mounted view that data changed, so they refetch at once instead of at the next poll. */
export const refreshAll = () => window.dispatchEvent(new Event("refresh"));

/** Loads `path`, keeps the previous data while refetching, and polls while the tab is visible. */
export function useApi<T>(path: string | null, every = 0) {
  const [state, set] = useState<{ path: string | null; data?: T; error?: string }>({ path });
  const seq = useRef(0);
  const load = useCallback(async () => {
    if (!path) return;
    const mine = ++seq.current;
    try {
      const data = await api<T>("GET", path);
      if (mine === seq.current) set({ path, data });
    } catch (e) {
      if (mine === seq.current) set((old) => ({ ...old, path, error: (e as Error).message }));
    }
  }, [path]);
  useEffect(() => {
    void load();
    const tick = () => { if (!document.hidden) void load(); };
    const timer = every ? setInterval(tick, every) : 0;
    window.addEventListener("refresh", load);
    document.addEventListener("visibilitychange", tick);
    return () => {
      seq.current++;
      clearInterval(timer);
      window.removeEventListener("refresh", load);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [load, every]);
  return { data: state.data, error: state.error, stale: state.path !== path, reload: load };
}
