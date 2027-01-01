const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });

export function ago(iso: string | null | undefined): string {
  if (!iso) return "";
  const s = (new Date(iso).getTime() - Date.now()) / 1000;
  const [n, unit] = Math.abs(s) < 60 ? [s, "second"] : Math.abs(s) < 3600 ? [s / 60, "minute"] : Math.abs(s) < 86400 ? [s / 3600, "hour"] : [s / 86400, "day"];
  return unit === "second" ? "just now" : rtf.format(Math.round(n as number), unit as Intl.RelativeTimeFormatUnit);
}
export const when = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString("en", { dateStyle: "medium", timeStyle: "short" }) : "";
export const clock = (iso: string) => new Date(iso).toLocaleTimeString("en", { hour12: false });
export const num = (n: number) => n.toLocaleString("en");
export const compact = (n: number) => (n < 10000 ? num(n) : new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 }).format(n));
export const usd = (n: number) => n.toLocaleString("en", { style: "currency", currency: "USD", maximumFractionDigits: n > 0 && n < 0.1 ? 4 : 2 });
export const words = (s: string) => s.replaceAll("_", " ");
export const sentence = (s: string) => { const t = words(s); return t.charAt(0).toUpperCase() + t.slice(1); };
export const PLATFORMS: Record<string, string> = {
  greenhouse: "Greenhouse", lever: "Lever", ashby: "Ashby", smartrecruiters: "SmartRecruiters", workday: "Workday",
  generic: "Other sites", github: "GitHub list", career_page: "Career page",
};
export const show = (v: unknown): string =>
  v === null || v === undefined || v === "" ? "Left blank" : v === true ? "Yes" : v === false ? "No" : Array.isArray(v) ? v.join(", ") : String(v);
