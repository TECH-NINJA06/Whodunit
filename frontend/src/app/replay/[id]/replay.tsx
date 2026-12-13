"use client";

import Link from "next/link";
import { use, useEffect, useMemo, useState } from "react";

import { type AccusationResult, ApiError, api } from "@/lib/api";

interface ReplayData {
  session_id: string;
  result: AccusationResult | null;
  timeline: {
    id: string;
    t_start: string;
    t_end: string;
    location: string;
    participants: string[];
    witnesses: string[];
    kind: string;
    description: string;
  }[];
  secrets: { owner: string; content: string }[];
  claims: {
    claim_id: string;
    speaker_id: string;
    turn: number;
    text: string;
    truth_value: boolean | null;
    source_utterance: string;
  }[];
  hints: { claim_id: string; conflicts_with: string; reason: string }[];
}

const TRUTH = {
  true: { label: "true", cls: "border-moss/60 text-moss" },
  false: { label: "lie", cls: "border-blood text-[#e07a74]" },
  null: { label: "unverified", cls: "border-line text-muted" },
} as const;

export function Replay({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [data, setData] = useState<ReplayData | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<ReplayData>(`/sessions/${id}/replay`)
      .then(setData)
      .catch((e: ApiError) => setError(e.message));
  }, [id]);

  const bySpeaker = useMemo(() => {
    const groups: Record<string, ReplayData["claims"]> = {};
    for (const c of data?.claims ?? []) (groups[c.speaker_id] ??= []).push(c);
    return groups;
  }, [data]);

  if (error) {
    return (
      <div className="p-10 text-center">
        <p className="font-typewriter text-paper">{error}</p>
        <Link href={`/play/${id}`} className="mt-4 inline-block text-brass underline">
          Back to the case
        </Link>
      </div>
    );
  }
  if (!data) return <p className="p-10 text-center font-typewriter text-muted">Loading the truth…</p>;

  const lies = data.claims.filter((c) => c.truth_value === false).length;
  return (
    <main className="mx-auto w-full max-w-5xl px-6 py-10">
      <Link href="/" className="font-typewriter text-sm tracking-widest text-muted hover:text-paper">
        ← WHODUNIT
      </Link>
      <h1 className="mt-4 font-typewriter text-3xl text-paper">What really happened</h1>
      {data.result && (
        <p className="mt-2 text-muted">
          Score {data.result.score.total}. The killer used {data.result.truth.method},{" "}
          {data.result.truth.motive}.
        </p>
      )}

      <div className="mt-8 grid gap-8 lg:grid-cols-[1fr_1fr]">
        <section>
          <h2 className="font-typewriter text-sm tracking-widest text-paper uppercase">The evening</h2>
          <ol className="mt-3 space-y-2 border-l border-line pl-4">
            {data.timeline.map((e) => (
              <li key={e.id} className="relative">
                <span
                  className={`absolute top-1.5 -left-[21px] h-2.5 w-2.5 rounded-full ${
                    e.kind === "crime" ? "bg-blood" : e.kind === "discovery" ? "bg-brass" : "bg-line"
                  }`}
                />
                <p className="text-xs text-muted tabular-nums">
                  {e.t_start}
                  {e.t_end !== e.t_start && `–${e.t_end}`} · {e.location}
                </p>
                <p className={`text-sm ${e.kind === "crime" ? "text-[#f3cfcb]" : "text-paper"}`}>
                  {e.description}
                </p>
                {e.witnesses.length > 0 && (
                  <p className="text-[11px] text-muted">witnessed by {e.witnesses.join(", ")}</p>
                )}
              </li>
            ))}
          </ol>

          <h2 className="mt-8 font-typewriter text-sm tracking-widest text-paper uppercase">Secrets</h2>
          <ul className="mt-3 space-y-2">
            {data.secrets.map((s, i) => (
              <li key={i} className="paper rounded-md p-3 text-sm">
                <span className="font-typewriter">{s.owner}:</span> {s.content}
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h2 className="font-typewriter text-sm tracking-widest text-paper uppercase">
            Everything they told you ({data.claims.length} statements, {lies} lies)
          </h2>
          {Object.keys(bySpeaker).length === 0 && (
            <p className="mt-3 text-sm text-muted">You did not question anyone.</p>
          )}
          {Object.entries(bySpeaker).map(([speaker, claims]) => (
            <div key={speaker} className="mt-4">
              <ul className="space-y-1.5">
                {claims.map((c) => {
                  const t = TRUTH[String(c.truth_value) as keyof typeof TRUTH];
                  return (
                    <li key={c.claim_id} className="rounded-md border border-line bg-panel p-2.5">
                      <div className="flex items-start justify-between gap-3">
                        <span className="text-sm text-paper">{c.text}</span>
                        <span className={`shrink-0 rounded border px-1.5 text-[10px] uppercase ${t.cls}`}>
                          {t.label}
                        </span>
                      </div>
                      <p className="mt-1 text-xs text-muted italic">“{c.source_utterance}”</p>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </section>
      </div>
    </main>
  );
}
