"use client";

import { motion } from "framer-motion";

const MOOD_STYLE: Record<string, string> = {
  calm: "bg-moss/20 text-moss border-moss/40",
  defensive: "bg-brass/15 text-brass border-brass/40",
  rattled: "bg-blood/20 text-[#e07a74] border-blood/50",
  hostile: "bg-blood/40 text-[#f3b3ae] border-blood",
  cooperative: "bg-sky-900/30 text-sky-300 border-sky-700/60",
};

export function MoodBadge({ mood }: { mood?: string }) {
  const m = mood ?? "calm";
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] uppercase tracking-wider ${MOOD_STYLE[m] ?? MOOD_STYLE.calm}`}
    >
      {m}
    </span>
  );
}

export function Panel({
  title,
  aside,
  children,
  className = "",
}: {
  title: string;
  aside?: React.ReactNode;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section
      className={`flex min-h-0 flex-col rounded-lg border border-line bg-panel ${className}`}
    >
      <header className="flex items-center justify-between border-b border-line px-4 py-2.5">
        <h2 className="font-typewriter text-sm tracking-widest text-paper uppercase">{title}</h2>
        {aside}
      </header>
      <div className="scroll-thin min-h-0 flex-1 overflow-y-auto p-4">{children}</div>
    </section>
  );
}

export function ActionMeter({ left, budget }: { left: number; budget: number }) {
  const pct = budget ? Math.max(0, Math.min(100, (left / budget) * 100)) : 0;
  const low = pct <= 20;
  return (
    <div className="flex items-center gap-3" aria-label={`${left} of ${budget} actions left`}>
      <div className="h-2 w-40 overflow-hidden rounded-full bg-panel-2">
        <motion.div
          className={`h-full ${low ? "bg-blood" : "bg-brass"}`}
          initial={false}
          animate={{ width: `${pct}%` }}
          transition={{ type: "spring", stiffness: 120, damping: 20 }}
        />
      </div>
      <span className={`font-typewriter text-sm tabular-nums ${low ? "text-[#e07a74]" : "text-paper"}`}>
        {left}/{budget} actions
      </span>
    </div>
  );
}

export function Dots() {
  return (
    <span className="inline-flex gap-1" aria-hidden>
      {[0, 1, 2].map((i) => (
        <motion.span
          key={i}
          className="h-1.5 w-1.5 rounded-full bg-muted"
          animate={{ opacity: [0.2, 1, 0.2] }}
          transition={{ duration: 1.2, repeat: Infinity, delay: i * 0.2 }}
        />
      ))}
    </span>
  );
}
