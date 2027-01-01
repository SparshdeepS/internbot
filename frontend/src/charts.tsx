import { useEffect, useRef, useState } from "react";
import { num } from "./format";

export interface Point { label: string; long: string; value: number }

function ceiling(max: number): number {
  if (max <= 4) return 4;
  const step = 10 ** Math.floor(Math.log10(max));
  return [1, 2, 4, 6, 8, 10].map((m) => m * step).find((v) => v >= max && v % 2 === 0)!; // even, so the middle tick is a whole number
}

/** Columns for one measure. Keyboard: focus the chart, then use the arrow keys. */
export function Columns({ title, points, color, unit }: { title: string; points: Point[]; color: string; unit: string }) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(480);
  const [at, setAt] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  useEffect(() => {
    if (!box.current) return;
    const ro = new ResizeObserver(([e]) => setWidth(e.contentRect.width));
    ro.observe(box.current);
    return () => ro.disconnect();
  }, [table]);
  const H = 150, left = 40, top = 10;
  const max = ceiling(Math.max(...points.map((p) => p.value), 0));
  const slot = (width - left) / points.length;
  const bar = Math.max(2, Math.min(24, slot - 2));
  const y = (v: number) => top + H - (v / max) * H;
  const total = points.reduce((n, p) => n + p.value, 0);
  const every = Math.ceil(points.length / Math.max(2, Math.floor(width / 80)));
  const hover = at === null ? null : points[at];
  return (
    <figure className="chart">
      <figcaption>
        <div><h3>{title}</h3><p className="dim">{num(total)} {unit} in this period</p></div>
        <button className="link" aria-pressed={table} onClick={() => setTable(!table)}>{table ? "Show chart" : "Show table"}</button>
      </figcaption>
      {table ? (
        <div className="scroll short"><table><thead><tr><th>Period</th><th className="n">{title}</th></tr></thead>
          <tbody>{[...points].reverse().map((p) => <tr key={p.long}><td>{p.long}</td><td className="n">{num(p.value)}</td></tr>)}</tbody></table></div>
      ) : (
        <div ref={box} className="plot" tabIndex={0} role="img" aria-label={`${title}: ${num(total)} ${unit}. Arrow keys read each period.`}
          onKeyDown={(e) => {
            const d = e.key === "ArrowRight" ? 1 : e.key === "ArrowLeft" ? -1 : 0;
            if (d) { e.preventDefault(); setAt((i) => Math.max(0, Math.min(points.length - 1, (i ?? (d > 0 ? -1 : points.length)) + d))); }
          }}
          onBlur={() => setAt(null)} onPointerLeave={() => setAt(null)}
          onPointerMove={(e) => {
            const x = e.clientX - e.currentTarget.getBoundingClientRect().left - left;
            setAt(x < 0 ? null : Math.min(points.length - 1, Math.floor(x / slot)));
          }}>
          <svg width={width} height={H + top + 24} aria-hidden>
            {[0, max / 2, max].map((t) => (
              <g key={t}>
                <line x1={left} x2={width} y1={y(t)} y2={y(t)} stroke={t ? "var(--grid)" : "var(--axis)"} />
                <text x={left - 8} y={y(t) + 4} textAnchor="end">{num(t)}</text>
              </g>
            ))}
            {points.map((p, i) => {
              const x = left + i * slot + (slot - bar) / 2, h = (p.value / max) * H, r = Math.min(4, bar / 2, h);
              return (
                <g key={p.long}>
                  {p.value > 0 && <path fill={color} opacity={at === null || at === i ? 1 : 0.45} d={`M${x},${top + H}v${-(h - r)}q0,${-r} ${r},${-r}h${bar - 2 * r}q${r},0 ${r},${r}v${h - r}z`} />}
                  {i % every === 0 && <text x={left + i * slot + slot / 2} y={H + top + 18} textAnchor="middle">{p.label}</text>}
                </g>
              );
            })}
          </svg>
          {hover && (
            <div className="tip" role="status" style={{ left: Math.min(Math.max(left + (at! + 0.5) * slot, 70), width - 70) }}>
              <b>{num(hover.value)}</b> {unit}<br /><span>{hover.long}</span>
            </div>
          )}
        </div>
      )}
    </figure>
  );
}

export function Meter({ value, max, label }: { value: number; max: number; label: string }) {
  const share = max ? Math.min(1, value / max) : value ? 1 : 0;
  const tone = share >= 1 ? "bad" : share >= 0.8 ? "warn" : "";
  return <div className={`meter ${tone}`} role="meter" aria-label={label} aria-valuenow={value} aria-valuemin={0} aria-valuemax={max}><i style={{ width: `${share * 100}%` }} /></div>;
}
