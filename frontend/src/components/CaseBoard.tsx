"use client";

import { AnimatePresence, motion } from "framer-motion";

import type { ClaimView, Hint } from "@/lib/api";

import { Panel } from "./bits";

export function CaseBoard({
  pinned,
  hints,
  hintsShown,
}: {
  pinned: ClaimView[];
  hints: Hint[];
  hintsShown: boolean;
}) {
  const flagged = new Set(hints.flatMap((h) => [h.claim_id, h.conflicts_with]));
  return (
    <Panel title="Case board" className="h-full">
      {pinned.length === 0 ? (
        <p className="text-sm text-muted">
          Pin statements from the interrogation to compare them here. Pinning is free.
        </p>
      ) : (
        <ul className="space-y-1.5">
          {pinned.map((c) => (
            <li
              key={c.claim_id}
              className={`rounded border px-2.5 py-1.5 text-xs leading-snug ${
                hintsShown && flagged.has(c.claim_id)
                  ? "border-blood bg-blood-dim/40 text-[#f3cfcb]"
                  : "border-line bg-noir/50 text-paper"
              }`}
            >
              {c.text}
            </li>
          ))}
        </ul>
      )}

      {hintsShown ? (
        <AnimatePresence>
          {hints.length > 0 && (
            <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="mt-5">
              <h3 className="mb-2 font-typewriter text-xs tracking-widest text-[#e07a74] uppercase">
                Contradictions ({hints.length})
              </h3>
              <ul className="space-y-2">
                {hints.map((h) => (
                  <motion.li
                    key={`${h.claim_id}-${h.conflicts_with}`}
                    initial={{ scale: 0.96, opacity: 0 }}
                    animate={{ scale: 1, opacity: 1 }}
                    className="rounded-md border border-blood bg-blood-dim/30 p-2.5 text-xs leading-snug text-[#f3cfcb]"
                  >
                    {h.reason.split(" / ").map((part, i) => (
                      <span key={i} className="block">
                        {i > 0 && <span className="my-0.5 block text-[10px] text-[#e07a74] uppercase">versus</span>}
                        {part}
                      </span>
                    ))}
                  </motion.li>
                ))}
              </ul>
            </motion.div>
          )}
        </AnimatePresence>
      ) : (
        <p className="mt-4 text-[11px] text-muted">
          Hard mode: contradictions are not flagged. Spot them yourself.
        </p>
      )}
    </Panel>
  );
}
