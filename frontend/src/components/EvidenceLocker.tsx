"use client";

import { motion } from "framer-motion";

import type { EvidenceView, Place } from "@/lib/api";

import { Panel } from "./bits";

export function EvidenceLocker({
  locations,
  searched,
  found,
  lastSearch,
  disabled,
  examineDisabled,
  onSearch,
  onExamine,
}: {
  locations: Place[];
  searched: Record<string, number>;
  found: EvidenceView[];
  lastSearch: { locationId: string; found: number; thorough: boolean } | null;
  disabled: boolean;
  examineDisabled: boolean;
  onSearch: (id: string) => void;
  onExamine: (id: string) => void;
}) {
  const nameOf = (id: string) => locations.find((l) => l.id === id)?.name ?? id;
  return (
    <Panel title="Evidence" className="h-full">
      <h3 className="mb-2 font-typewriter text-xs tracking-widest text-muted uppercase">
        Search a room (2 actions)
      </h3>
      <ul className="grid grid-cols-2 gap-1.5">
        {locations.map((l) => {
          const n = searched[l.id] ?? 0;
          return (
            <li key={l.id}>
              <button
                onClick={() => onSearch(l.id)}
                disabled={disabled}
                title={l.description}
                className="w-full rounded-md border border-line px-2 py-1.5 text-left text-xs text-paper transition hover:border-brass/60 disabled:opacity-40"
              >
                <span className="block truncate">{l.name}</span>
                <span className="block text-[10px] text-muted">
                  {n === 0 ? "not searched" : n === 1 ? "searched · search again: thorough" : "searched thoroughly"}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
      {lastSearch && (
        <p className="mt-2 text-xs text-muted" role="status">
          {lastSearch.thorough ? "Thorough search of the " : "Searched the "}
          {nameOf(lastSearch.locationId)}:{" "}
          {lastSearch.found ? `${lastSearch.found} new item(s).` : "nothing new."}
        </p>
      )}

      <h3 className="mt-5 mb-2 font-typewriter text-xs tracking-widest text-muted uppercase">
        Found ({found.length})
      </h3>
      {found.length === 0 && <p className="text-sm text-muted">Nothing yet.</p>}
      <ul className="space-y-2">
        {found.map((e) => (
          <motion.li
            key={e.id}
            initial={{ opacity: 0, rotate: -2, y: 6 }}
            animate={{ opacity: 1, rotate: 0, y: 0 }}
            className="paper rounded-md p-3 shadow-md shadow-black/40"
          >
            <div className="flex items-baseline justify-between gap-2">
              <span className="font-typewriter text-sm capitalize">{e.kind}</span>
              <span className="text-[11px] text-ink/60">{e.location_name}</span>
            </div>
            {e.description ? (
              <p className="mt-1 text-sm leading-snug text-ink/90">{e.description}</p>
            ) : (
              <button
                onClick={() => onExamine(e.id)}
                disabled={examineDisabled}
                className="mt-1 text-xs font-semibold text-ink/70 underline decoration-dotted underline-offset-2 hover:text-ink disabled:opacity-40"
              >
                Examine (free)
              </button>
            )}
          </motion.li>
        ))}
      </ul>
    </Panel>
  );
}
