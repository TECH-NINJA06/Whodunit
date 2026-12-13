"use client";

import type { Opening, Person } from "@/lib/api";

import { MoodBadge, Panel } from "./bits";

export function CaseFilePanel({
  opening,
  moods,
  selected,
  onSelect,
}: {
  opening: Opening;
  moods: Record<string, string>;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const cf = opening.case_file;
  return (
    <Panel title="Case file" className="h-full">
      <div className="paper rounded-md p-4 shadow-lg shadow-black/40">
        <p className="font-typewriter text-[11px] tracking-widest text-ink/60 uppercase">
          {cf.theme}
        </p>
        <h3 className="mt-1 font-typewriter text-lg leading-tight">{cf.victim.name}</h3>
        <p className="text-sm text-ink/70">{cf.victim.role}</p>
        <dl className="mt-3 space-y-1 text-sm">
          <div className="flex justify-between gap-2">
            <dt className="text-ink/60">Found in</dt>
            <dd className="font-medium">{cf.scene_name}</dd>
          </div>
          <div className="flex justify-between gap-2">
            <dt className="text-ink/60">At</dt>
            <dd className="font-medium tabular-nums">{cf.discovered_at}</dd>
          </div>
          <div className="flex justify-between gap-2">
            <dt className="text-ink/60">By</dt>
            <dd className="font-medium">{cf.discovered_by.map((p) => p.name).join(", ")}</dd>
          </div>
        </dl>
      </div>

      <h3 className="mt-5 mb-2 font-typewriter text-xs tracking-widest text-muted uppercase">
        Suspects
      </h3>
      <ul className="space-y-1.5">
        {opening.suspects.map((s: Person) => (
          <li key={s.id}>
            <button
              onClick={() => onSelect(s.id)}
              className={`flex w-full items-center justify-between gap-2 rounded-md border px-3 py-2 text-left transition ${
                selected === s.id
                  ? "border-brass/70 bg-panel-2"
                  : "border-transparent hover:border-line hover:bg-panel-2/60"
              }`}
            >
              <span>
                <span className="block text-sm text-paper">{s.name}</span>
                <span className="block text-xs text-muted">{s.role}</span>
              </span>
              <MoodBadge mood={moods[s.id]} />
            </button>
          </li>
        ))}
      </ul>
    </Panel>
  );
}
