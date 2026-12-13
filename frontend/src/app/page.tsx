"use client";

import { motion } from "framer-motion";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { Commission } from "@/components/Commission";
import { VerifyDraft } from "@/components/VerifyDraft";
import { type CaseSummary, type Difficulty, type Opening, ApiError, api } from "@/lib/api";

const LEVELS: { id: Difficulty; actions: number; blurb: string }[] = [
  { id: "easy", actions: 60, blurb: "Clumsy liars who crack after one good confrontation. Contradictions are flagged for you." },
  { id: "normal", actions: 40, blurb: "Consistent liars who crack after two or three strong confrontations." },
  { id: "hard", actions: 30, blurb: "Steadier nerves, fewer actions, and no contradiction hints. Trust your own notes." },
];

export default function Home() {
  const router = useRouter();
  const [cases, setCases] = useState<CaseSummary[] | null>(null);
  const [level, setLevel] = useState<Difficulty>("normal");
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState<string | null>(null);

  const loadCases = useCallback(() => {
    api<CaseSummary[]>("/cases?include_drafts=true")
      .then(setCases)
      .catch((e: ApiError) => setError(e.message));
  }, []);

  useEffect(() => {
    loadCases();
  }, [loadCases]);

  const start = async (caseId: string) => {
    setStarting(caseId);
    try {
      const opening = await api<Opening>("/sessions", {
        method: "POST",
        body: JSON.stringify({ case_id: caseId, difficulty: level }),
      });
      router.push(`/play/${opening.session_id}`);
    } catch (e) {
      setError((e as Error).message);
      setStarting(null);
    }
  };

  return (
    <main className="mx-auto w-full max-w-4xl px-6 py-14">
      <motion.h1
        initial={{ opacity: 0, y: -8 }}
        animate={{ opacity: 1, y: 0 }}
        className="font-typewriter text-5xl tracking-[0.2em] text-paper"
      >
        WHODUNIT
      </motion.h1>
      <p className="mt-3 max-w-2xl text-muted">
        Every suspect has a story, and every story is checked against everything they have already
        said. Question them, search the house, confront them with what you find, then name the
        killer, the method and the motive.
      </p>

      <h2 className="mt-10 font-typewriter text-sm tracking-widest text-paper uppercase">
        Difficulty
      </h2>
      <div className="mt-3 grid gap-3 sm:grid-cols-3">
        {LEVELS.map((l) => (
          <button
            key={l.id}
            onClick={() => setLevel(l.id)}
            className={`rounded-lg border p-4 text-left transition ${
              level === l.id ? "border-brass bg-panel-2" : "border-line bg-panel hover:border-paper/30"
            }`}
          >
            <span className="flex items-baseline justify-between">
              <span className="font-typewriter text-lg text-paper capitalize">{l.id}</span>
              <span className="text-xs text-muted">{l.actions} actions</span>
            </span>
            <span className="mt-1 block text-sm text-muted">{l.blurb}</span>
          </button>
        ))}
      </div>

      <h2 className="mt-10 font-typewriter text-sm tracking-widest text-paper uppercase">Cases</h2>
      {error && (
        <p role="alert" className="mt-3 rounded-md border border-blood/60 bg-blood-dim/30 p-3 text-sm text-[#f3cfcb]">
          {error}
        </p>
      )}
      {!cases && !error && <p className="mt-3 text-muted">Loading cases…</p>}
      <ul className="mt-3 space-y-3">
        {cases?.map((c) => (
          <li key={c.case_id} className="paper flex items-center justify-between gap-4 rounded-lg p-5 shadow-lg shadow-black/40">
            <div>
              <p className="font-typewriter text-xs tracking-widest text-ink/60 uppercase">{c.theme}</p>
              <p className="mt-1 font-typewriter text-xl">The death of {c.victim}</p>
              <p className="text-sm text-ink/70">
                {c.suspects} suspects
                {c.status === "draft" && (
                  <span
                    className="ml-2 rounded border border-ink/30 px-1.5 text-[10px] tracking-wider uppercase"
                    title="Written by the Director; not yet checked by the Verifier"
                  >
                    generated draft
                  </span>
                )}
              </p>
              {c.status === "draft" && <VerifyDraft caseId={c.case_id} onDone={loadCases} />}
            </div>
            <button
              onClick={() => start(c.case_id)}
              disabled={starting !== null}
              className="shrink-0 rounded-md bg-ink px-5 py-2.5 font-typewriter text-paper transition hover:bg-blood disabled:opacity-50"
            >
              {starting === c.case_id ? "Opening…" : "Take the case"}
            </button>
          </li>
        ))}
      </ul>

      <Commission onDone={loadCases} />

      <p className="mt-6 text-sm text-muted">
        Or watch the machines play:{" "}
        <Link href="/arena" className="text-brass underline">
          the arena
        </Link>{" "}
        pits a detective agent against the suspects.
      </p>

      <section className="mt-12 grid gap-4 text-sm text-muted sm:grid-cols-2">
        <div>
          <h3 className="font-typewriter text-paper">Actions</h3>
          <p className="mt-1">Asking a question or confronting a suspect costs 1. Searching a room costs 2; search it again to look more thoroughly. Examining and pinning are free.</p>
        </div>
        <div>
          <h3 className="font-typewriter text-paper">Scoring</h3>
          <p className="mt-1">Killer 60, method 20, motive 20, plus a bonus for unused actions. Name the wrong killer and the case is lost.</p>
        </div>
      </section>
    </main>
  );
}
