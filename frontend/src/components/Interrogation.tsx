"use client";

import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";

import type { ClaimView, EvidenceView, Person, TranscriptTurn } from "@/lib/api";

import { Dots, MoodBadge, Panel } from "./bits";

export function Interrogation({
  suspect,
  mood,
  turns,
  thinking,
  found,
  pinnedIds,
  disabled,
  onAsk,
  onConfront,
  onPin,
}: {
  suspect: Person | null;
  mood?: string;
  turns: TranscriptTurn[];
  thinking: boolean;
  found: EvidenceView[];
  pinnedIds: Set<string>;
  disabled: boolean;
  onAsk: (text: string) => void;
  onConfront: (evidenceId: string, text: string) => void;
  onPin: (claimId: string) => void;
}) {
  const [text, setText] = useState("");
  const [evidence, setEvidence] = useState("");
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns, thinking]);

  if (!suspect) {
    return (
      <Panel title="Interrogation" className="h-full">
        <div className="flex h-full items-center justify-center text-center text-muted">
          <p className="max-w-xs font-typewriter">
            Choose a suspect from the case file to begin questioning.
          </p>
        </div>
      </Panel>
    );
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const q = text.trim();
    if (!q && !evidence) return;
    if (evidence) onConfront(evidence, q || "Can you explain this?");
    else onAsk(q);
    setText("");
    setEvidence("");
  };

  const shown = (id: string | null) => found.find((e) => e.id === id);

  return (
    <Panel
      title={`Interrogating ${suspect.name}`}
      aside={<MoodBadge mood={mood} />}
      className="h-full"
    >
      <div className="flex min-h-full flex-col">
        <div className="flex-1 space-y-5">
          {turns.length === 0 && !thinking && (
            <p className="text-sm text-muted">
              {suspect.name}, {suspect.role}, waits for your first question. Every question costs one
              action.
            </p>
          )}
          <AnimatePresence initial={false}>
            {turns.map((t, i) => (
              <motion.div
                key={i}
                initial={{ opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                className="space-y-2"
              >
                <div className="ml-auto max-w-[85%] rounded-lg rounded-br-sm bg-panel-2 px-3 py-2 text-sm text-paper">
                  {t.evidence_id && (
                    <span className="mb-1 block font-typewriter text-[11px] tracking-wider text-brass uppercase">
                      Shows: {shown(t.evidence_id)?.kind ?? t.evidence_id}
                    </span>
                  )}
                  {t.question}
                </div>
                {(t.reply || !t.streaming) && (
                  <div className="paper max-w-[90%] rounded-lg rounded-bl-sm px-3 py-2 font-typewriter text-[15px] leading-relaxed">
                    {t.reply}
                  </div>
                )}
                {t.claims.length > 0 && (
                  <ul className="flex max-w-[90%] flex-wrap gap-1.5">
                    {t.claims.map((c: ClaimView) => (
                      <li key={c.claim_id}>
                        <button
                          onClick={() => onPin(c.claim_id)}
                          disabled={pinnedIds.has(c.claim_id)}
                          title={pinnedIds.has(c.claim_id) ? "Pinned" : "Pin to the case board"}
                          className="rounded border border-line bg-noir/60 px-2 py-0.5 text-left text-[11px] text-muted transition hover:border-brass/60 hover:text-paper disabled:border-brass/40 disabled:text-brass"
                        >
                          {pinnedIds.has(c.claim_id) ? "Pinned · " : "Pin · "}
                          {c.text.replace(/^[^:]+:\s*/, "")}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </motion.div>
            ))}
          </AnimatePresence>
          {thinking && (
            <div className="flex items-center gap-2 text-sm text-muted">
              <span className="font-typewriter">{suspect.name} considers the question</span>
              <Dots />
            </div>
          )}
          <div ref={end} />
        </div>

        <form onSubmit={submit} className="sticky bottom-0 mt-4 space-y-2 bg-panel pt-2">
          <div className="flex gap-2">
            <select
              value={evidence}
              onChange={(e) => setEvidence(e.target.value)}
              disabled={disabled || found.length === 0}
              className="min-w-0 flex-1 rounded-md border border-line bg-noir px-2 py-2 text-sm text-paper disabled:opacity-50"
              aria-label="Evidence to show"
            >
              <option value="">
                {found.length ? "Show evidence (optional)" : "No evidence found yet"}
              </option>
              {found.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.kind}: {e.location_name}
                </option>
              ))}
            </select>
          </div>
          <div className="flex gap-2">
            <input
              value={text}
              onChange={(e) => setText(e.target.value)}
              disabled={disabled}
              maxLength={500}
              placeholder={
                evidence ? "What do you ask about it?" : `Ask ${suspect.name} a question`
              }
              className="min-w-0 flex-1 rounded-md border border-line bg-noir px-3 py-2 text-sm text-paper placeholder:text-muted/70 focus:border-brass/60 focus:outline-none disabled:opacity-50"
            />
            <button
              type="submit"
              disabled={disabled || (!text.trim() && !evidence)}
              className="rounded-md bg-brass px-4 py-2 text-sm font-semibold text-ink transition hover:brightness-110 disabled:opacity-40"
            >
              {evidence ? "Confront (1)" : "Ask (1)"}
            </button>
          </div>
        </form>
      </div>
    </Panel>
  );
}
