import { cn } from "@/lib/cn";
import type { SummaryCrossRead, SummaryFlag, SummaryRow, TickerSummary } from "@/lib/api";

/** Seven rows, flags and cross-reads. Only warnings carry color; nothing is "good". */
export function PreTradeRead({ summary }: { summary: TickerSummary | null }) {
  if (summary == null) {
    return null;
  }
  return (
    <section className="rounded border border-line" aria-label="Pre-trade read">
      <Flags flags={summary.flags} />
      <CrossReads reads={summary.cross_reads} />
      {summary.rows.map((row) => (
        <Row key={row.key} row={row} />
      ))}
      <p className="px-4 py-2 text-[11px] text-mute">
        Computed from stored rows with fixed rules. No verdict and no score. ROIC taxes EBIT at 21%
        on equity plus net debt, with cash netted and securities not.
      </p>
    </section>
  );
}

function Flags({ flags }: { flags: SummaryFlag[] }) {
  const fired = flags
    .filter((flag) => flag.state === "fired")
    .sort((a, b) => Number(b.severity === "red") - Number(a.severity === "red"));
  const unknown = flags.filter((flag) => flag.state === "unknown");
  const clear = flags.filter((flag) => flag.state === "clear");
  return (
    <div className="space-y-1.5 border-b border-line px-4 py-3">
      <h2 className="text-[11px] uppercase tracking-wide text-mute">Risk flags</h2>
      {fired.length ? (
        <ul className="grid gap-x-6 gap-y-1.5 text-[13px] lg:grid-cols-2">
          {fired.map((flag) => (
            <li key={flag.rule} className="flex gap-2">
              <span
                className={cn(
                  "w-32 shrink-0 font-medium",
                  flag.severity === "red" ? "text-down" : "text-warning",
                )}
              >
                {flag.label}
              </span>
              <span className="text-text-primary">
                {flag.detail}
                {flag.as_of ? <span className="text-mute"> · {flag.as_of}</span> : null}
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-[13px] text-text-secondary">No rule fired among those checked.</p>
      )}
      {unknown.length ? (
        <p className="text-[12px] text-text-secondary">
          <span className="font-medium">Could not check:</span>{" "}
          {unknown.map((flag) => `${flag.label} (${flag.detail})`).join("; ")}
        </p>
      ) : null}
      {clear.length ? (
        <details className="text-[12px] text-mute">
          <summary className="cursor-pointer">Checked, not fired ({clear.length})</summary>
          <ul className="mt-1 grid gap-x-6 lg:grid-cols-2">
            {clear.map((flag) => (
              <li key={flag.rule}>
                {flag.label}: {flag.detail}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </div>
  );
}

function CrossReads({ reads }: { reads: SummaryCrossRead[] }) {
  if (reads.length === 0) {
    return null;
  }
  return (
    <div className="border-b border-line px-4 py-3">
      <h2 className="mb-2 text-[11px] uppercase tracking-wide text-mute">
        What does not line up, and what to settle
      </h2>
      <ul className="grid gap-x-6 gap-y-2 text-[13px] lg:grid-cols-2 xl:grid-cols-3">
        {reads.map((read) => (
          <li key={read.key}>
            <p className="font-medium text-text-primary">{read.title}</p>
            <p className="text-text-secondary">{read.detail}</p>
            <p className="text-text-primary">{read.question}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Row({ row }: { row: SummaryRow }) {
  return (
    <div className="grid gap-x-6 gap-y-3 border-b border-line px-4 py-2.5 lg:grid-cols-[130px_minmax(0,13fr)_minmax(0,10fr)]">
      <div>
        <h3 className="text-[13px] font-medium text-text-primary">{row.title}</h3>
        <p className="text-[11px] text-mute">{[row.as_of, row.source].filter(Boolean).join(" · ")}</p>
      </div>
      <dl className="grid grid-cols-2 content-start gap-x-4 gap-y-2 sm:grid-cols-3 xl:grid-cols-5">
        {row.metrics.map((metric) => (
          <div key={metric.label}>
            <dt className="text-[11px] text-mute">{metric.label}</dt>
            <dd className="text-[15px] tabular-nums text-text-primary">{metric.value}</dd>
            {metric.compare ? <dd className="text-[11px] text-mute">{metric.compare}</dd> : null}
          </div>
        ))}
      </dl>
      <div className="space-y-1 text-[12px] leading-[18px] text-text-secondary">
        {row.relations.map((text) => (
          <p key={text}>{text}</p>
        ))}
        {row.unavailable.length ? (
          <p className="text-[12px] text-mute">Unavailable: {row.unavailable.join("; ")}</p>
        ) : null}
      </div>
    </div>
  );
}
