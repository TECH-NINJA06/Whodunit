"use client";

import Link from "next/link";
import { use, useMemo, useState } from "react";

import { AccuseDialog, ResultPanel } from "@/components/Accusation";
import { ActionMeter } from "@/components/bits";
import { CaseBoard } from "@/components/CaseBoard";
import { CaseFilePanel } from "@/components/CaseFilePanel";
import { EvidenceLocker } from "@/components/EvidenceLocker";
import { Interrogation } from "@/components/Interrogation";
import { useGame } from "@/lib/useGame";

export function Board({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { state, interrogate, confront, search, examine, pin, accuse, clearError } = useGame(id);
  const [selected, setSelected] = useState<string | null>(null);
  const [accusing, setAccusing] = useState(false);
  const pinnedIds = useMemo(() => new Set(state.pinned.map((c) => c.claim_id)), [state.pinned]);

  if (state.loading) {
    return <p className="p-10 text-center font-typewriter text-muted">Opening the case file…</p>;
  }
  if (!state.opening) {
    return (
      <div className="p-10 text-center">
        <p className="font-typewriter text-paper">{state.error ?? "This case could not be opened."}</p>
        <Link href="/" className="mt-4 inline-block text-brass underline">
          Back to the cases
        </Link>
      </div>
    );
  }
  const opening = state.opening;
  if (state.status === "closed" && state.result) {
    return <ResultPanel sessionId={id} opening={opening} result={state.result} />;
  }

  const suspect = opening.suspects.find((s) => s.id === selected) ?? null;
  const outOfActions = state.actionsLeft <= 0;
  const hintsShown = opening.difficulty !== "hard";

  return (
    <div className="flex h-dvh flex-col">
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-line px-5 py-3">
        <div className="flex items-baseline gap-3">
          <Link href="/" className="font-typewriter text-xl tracking-widest text-paper">
            WHODUNIT
          </Link>
          <span className="text-sm text-muted">{opening.case_file.theme}</span>
          <span className="rounded-full border border-line px-2 py-0.5 text-[11px] tracking-wider text-muted uppercase">
            {opening.difficulty}
          </span>
          {!state.connected && <span className="text-xs text-[#e07a74]">reconnecting…</span>}
        </div>
        <div className="flex items-center gap-4">
          <ActionMeter left={state.actionsLeft} budget={opening.budget} />
          <button
            onClick={() => setAccusing(true)}
            className="rounded-md bg-blood px-4 py-1.5 text-sm font-semibold text-paper transition hover:brightness-110"
          >
            Accuse
          </button>
        </div>
      </header>

      {(state.error || outOfActions) && (
        <div
          role="alert"
          className="flex items-center justify-between gap-3 border-b border-blood/50 bg-blood-dim/40 px-5 py-2 text-sm text-[#f3cfcb]"
        >
          <span>{state.error ?? "No actions left. Time to make your accusation."}</span>
          {state.error && (
            <button onClick={clearError} className="text-xs underline">
              dismiss
            </button>
          )}
        </div>
      )}

      <main className="grid min-h-0 flex-1 grid-cols-1 gap-3 p-3 lg:grid-cols-[18rem_1fr_22rem]">
        <CaseFilePanel
          opening={opening}
          moods={state.moods}
          selected={selected}
          onSelect={setSelected}
        />
        <Interrogation
          suspect={suspect}
          mood={suspect ? state.moods[suspect.id] : undefined}
          turns={suspect ? (state.transcripts[suspect.id] ?? []) : []}
          thinking={Boolean(suspect && state.thinking?.suspectId === suspect.id)}
          found={state.found}
          pinnedIds={pinnedIds}
          disabled={state.busy || outOfActions}
          onAsk={(text) => suspect && interrogate(suspect.id, text)}
          onConfront={(ev, text) => suspect && confront(suspect.id, ev, text)}
          onPin={pin}
        />
        <div className="grid min-h-0 grid-rows-2 gap-3">
          <EvidenceLocker
            locations={opening.locations}
            searched={state.searched}
            found={state.found}
            lastSearch={state.lastSearch}
            disabled={state.busy || state.actionsLeft < 2}
            examineDisabled={state.busy}
            onSearch={search}
            onExamine={examine}
          />
          <CaseBoard pinned={state.pinned} hints={state.hints} hintsShown={hintsShown} />
        </div>
      </main>

      <AccuseDialog
        opening={opening}
        open={accusing}
        onClose={() => setAccusing(false)}
        onAccuse={async (k, m, mo) => {
          await accuse(k, m, mo);
          setAccusing(false);
        }}
      />
    </div>
  );
}
