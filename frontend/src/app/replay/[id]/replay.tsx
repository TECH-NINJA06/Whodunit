"use client";

import Link from "next/link";
import { use, useEffect, useMemo, useState } from "react";

import { type AccusationResult, ApiError, api } from "@/lib/api";

interface ReplayClaim {
  claim_id: string;
  speaker_id: string;
  turn: number;
  text: string;
  truth_value: boolean | null;
  source_utterance: string;
}

interface LogEntry {
  seq: number;
  action: "interrogate" | "confront" | "search" | "examine" | "pin" | "accuse";
  suspect_id: string | null;
  location_id: string | null;
  evidence_id: string | null;
  question: string | null;
  reply: string | null;
  claim_ids: string[];
  hints: { claim_id: string; conflicts_with: string; reason: string }[];
  actions_left: number;
}

interface TurnMeta {
  intent: "truth" | "lie" | "repair" | "crack" | "deflect";
  secret: string | null;
  intent_reason: string;
  outcome: string;
  pressure: number;
  mood: string;
  repairs: number;
  question: string;
  reply: string;
}

interface Whisper {
  after_seq: number;
  from: string;
  to: string;
  text: string;
  evidence: string[];
  secrets_out: string[];
}

interface ReplayData {
  session_id: string;
  result: AccusationResult | null;
  cast: Record<string, string>;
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
  secrets: { id: string; owner_id: string; owner: string; content: string }[];
  claims: ReplayClaim[];
  log: LogEntry[];
  hints: { claim_id: string; conflicts_with: string; reason: string }[];
  suspects: Record<string, { final_pressure: number; revealed: string[]; turns: TurnMeta[] }>;
  offscreen?: Whisper[];
  framing?: { target: string; kind: "sighting" | "insinuation"; time: string } | null;
}

const TRUTH = {
  true: { label: "true", cls: "border-moss/60 text-moss" },
  false: { label: "lie", cls: "border-blood text-[#e07a74]" },
  null: { label: "unverified", cls: "border-line text-muted" },
} as const;

const INTENT: Record<TurnMeta["intent"], { label: string; cls: string }> = {
  truth: { label: "telling the truth", cls: "bg-moss/20 text-moss" },
  lie: { label: "lying to protect", cls: "bg-blood/25 text-[#f3cfcb]" },
  repair: { label: "explaining away the evidence to protect", cls: "bg-blood/25 text-[#f3cfcb]" },
  crack: { label: "cracked and admitted", cls: "bg-brass/25 text-brass" },
  deflect: { label: "stonewalling", cls: "bg-line text-muted" },
};

type Tab = "interrogation" | "evening" | "secrets";

export function Replay({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const [data, setData] = useState<ReplayData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("interrogation");

  useEffect(() => {
    api<ReplayData>(`/sessions/${id}/replay`)
      .then(setData)
      .catch((e: ApiError) => setError(e.message));
  }, [id]);

  const steps = useMemo(() => (data ? buildSteps(data) : []), [data]);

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
  const caught = new Set(data.hints.map((h) => h.claim_id));
  const liesCaught = data.claims.filter((c) => c.truth_value === false && caught.has(c.claim_id)).length;

  return (
    <main className="mx-auto w-full max-w-5xl px-6 py-10">
      <Link href="/" className="font-typewriter text-sm tracking-widest text-muted hover:text-paper">
        ← WHODUNIT
      </Link>
      <h1 className="mt-4 font-typewriter text-3xl text-paper">What really happened</h1>
      {data.result && (
        <p className="mt-2 text-muted">
          Score {data.result.score.total}. {data.cast[data.result.truth.killer_id] ?? "The killer"} used{" "}
          {data.result.truth.method}, {data.result.truth.motive}.
        </p>
      )}
      <p className="mt-1 text-sm text-muted">
        {data.claims.length} statements, {lies} of them lies; the board flagged {liesCaught}.
      </p>
      {data.framing && (
        <p className="mt-4 rounded-md border border-blood/60 bg-blood-dim/30 p-3 text-sm text-[#f3cfcb]">
          The killer was framing {data.framing.target}
          {data.framing.kind === "sighting"
            ? `, with a false sighting around ${data.framing.time}.`
            : `, steering you toward them as the one to ask about ${data.framing.time}.`}
        </p>
      )}

      <nav className="mt-8 flex gap-1 border-b border-line">
        {(
          [
            ["interrogation", "Interrogation, with the truth"],
            ["evening", "The evening"],
            ["secrets", "Secrets"],
          ] as [Tab, string][]
        ).map(([t, label]) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`-mb-px border-b-2 px-3 py-2 font-typewriter text-sm ${
              tab === t ? "border-brass text-paper" : "border-transparent text-muted hover:text-paper"
            }`}
          >
            {label}
          </button>
        ))}
      </nav>

      {tab === "interrogation" && <Interrogation data={data} steps={steps} />}
      {tab === "evening" && <Evening data={data} />}
      {tab === "secrets" && (
        <ul className="mt-5 space-y-2">
          {data.secrets.map((s) => (
            <li key={s.id} className="paper rounded-md p-3 text-sm">
              <span className="font-typewriter">{s.owner}:</span> {s.content}
              {data.suspects[s.owner_id]?.revealed.includes(s.id) && (
                <span className="ml-2 rounded border border-ink/40 px-1 text-[10px] uppercase">admitted</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </main>
  );
}

type Step =
  | { kind: "question"; entry: LogEntry; meta: TurnMeta | null }
  | { kind: "search"; entry: LogEntry }
  | { kind: "whisper"; whisper: Whisper };

function buildSteps(data: ReplayData): Step[] {
  const turnIndex: Record<string, number> = {};
  const whispers = data.offscreen ?? [];
  const steps: Step[] = [];
  for (const entry of data.log) {
    if (entry.action === "interrogate" || entry.action === "confront") {
      const sid = entry.suspect_id ?? "";
      const k = turnIndex[sid] ?? 0;
      turnIndex[sid] = k + 1;
      steps.push({ kind: "question", entry, meta: data.suspects[sid]?.turns[k] ?? null });
    } else if (entry.action === "search") {
      steps.push({ kind: "search", entry });
    }
    for (const w of whispers) if (w.after_seq === entry.seq) steps.push({ kind: "whisper", whisper: w });
  }
  return steps;
}

function Interrogation({ data, steps }: { data: ReplayData; steps: Step[] }) {
  const claims = useMemo(() => Object.fromEntries(data.claims.map((c) => [c.claim_id, c])), [data]);
  const secrets = useMemo(() => Object.fromEntries(data.secrets.map((s) => [s.id, s.content])), [data]);
  if (steps.length === 0) return <p className="mt-5 text-sm text-muted">You did not question anyone.</p>;
  return (
    <ol className="mt-5 space-y-3">
      {steps.map((step, i) => {
        if (step.kind === "search") {
          return (
            <li key={i} className="text-xs text-muted">
              Searched {step.entry.location_id?.replaceAll("_", " ")}
            </li>
          );
        }
        if (step.kind === "whisper") {
          return (
            <li key={i} className="rounded-md border border-dashed border-line p-2.5 text-sm text-muted italic">
              Off-screen, {step.whisper.from} to {step.whisper.to}: “{step.whisper.text.split(": ").slice(1).join(": ")}”
            </li>
          );
        }
        const { entry, meta } = step;
        const who = data.cast[entry.suspect_id ?? ""] ?? entry.suspect_id;
        const intent = meta ? INTENT[meta.intent] : null;
        return (
          <li key={i} className="rounded-lg border border-line bg-panel p-4">
            <p className="text-sm text-muted">
              <span className="font-typewriter text-paper">You</span>
              {entry.action === "confront" && entry.evidence_id && (
                <span className="ml-1 text-xs">(showing {entry.evidence_id.replace(/^ev_/, "").replaceAll("_", " ")})</span>
              )}
              : {entry.question}
            </p>
            <p className="mt-2 text-sm text-paper">
              <span className="font-typewriter">{who}:</span> {entry.reply}
            </p>
            {meta && intent && (
              <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
                <span className={`rounded px-2 py-0.5 ${intent.cls}`}>
                  {intent.label}
                  {meta.secret && meta.intent !== "truth" && meta.intent !== "deflect" && (
                    <>: {secrets[meta.secret] ?? meta.secret}</>
                  )}
                </span>
                <span className="flex items-center gap-1.5 text-muted" title={`pressure ${meta.pressure}`}>
                  pressure
                  <span className="inline-block h-1.5 w-20 overflow-hidden rounded bg-line">
                    <span className="block h-full bg-blood" style={{ width: `${Math.round(meta.pressure * 100)}%` }} />
                  </span>
                  {meta.mood}
                </span>
                {meta.repairs > 0 && (
                  <span className="text-muted">
                    {meta.repairs} draft{meta.repairs > 1 ? "s" : ""} rejected by the consistency engine
                  </span>
                )}
              </div>
            )}
            {entry.claim_ids.length > 0 && (
              <ul className="mt-3 space-y-1">
                {entry.claim_ids.map((cid) => {
                  const c = claims[cid];
                  if (!c) return null;
                  const t = TRUTH[String(c.truth_value) as keyof typeof TRUTH];
                  return (
                    <li key={cid} className="flex items-start justify-between gap-3 text-xs">
                      <span className="text-muted">{c.text}</span>
                      <span className={`shrink-0 rounded border px-1.5 text-[10px] uppercase ${t.cls}`}>{t.label}</span>
                    </li>
                  );
                })}
              </ul>
            )}
            {entry.hints.length > 0 && (
              <p className="mt-2 text-xs text-brass">Flagged on your board: {entry.hints[0].reason}</p>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function Evening({ data }: { data: ReplayData }) {
  return (
    <ol className="mt-5 space-y-2 border-l border-line pl-4">
      {data.timeline.map((e) => (
        <li key={e.id} className="relative">
          <span
            className={`absolute top-1.5 -left-[21px] h-2.5 w-2.5 rounded-full ${
              e.kind === "crime" ? "bg-blood" : e.kind === "discovery" ? "bg-brass" : "bg-line"
            }`}
          />
          <p className="text-xs text-muted tabular-nums">
            {e.t_start}
            {e.t_end !== e.t_start && `–${e.t_end}`} · {e.location} · {e.participants.join(", ")}
          </p>
          <p className={`text-sm ${e.kind === "crime" ? "text-[#f3cfcb]" : "text-paper"}`}>{e.description}</p>
          {e.witnesses.length > 0 && <p className="text-[11px] text-muted">witnessed by {e.witnesses.join(", ")}</p>}
        </li>
      ))}
    </ol>
  );
}
