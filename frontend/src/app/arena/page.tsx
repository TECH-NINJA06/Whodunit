"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";

import { Dots } from "@/components/bits";
import {
  type ArenaRow,
  type ArenaRun,
  type CaseSummary,
  type Difficulty,
  type Job,
  ApiError,
  api,
} from "@/lib/api";

const short = (model: string) => model.replace(/^(ollama_chat|groq|gemini)\//, "").replace(/^openai\//, "");

export default function Arena() {
  const [cases, setCases] = useState<CaseSummary[]>([]);
  const [models, setModels] = useState<string[]>([]);
  const [profiles, setProfiles] = useState<string[]>([]);
  const [board, setBoard] = useState<{ leaderboard: ArenaRow[]; runs: ArenaRun[] } | null>(null);
  const [form, setForm] = useState({
    case_id: "",
    difficulty: "normal" as Difficulty,
    profile: "methodical",
    detective_model: "",
    suspect_model: "",
    repeat: 1,
  });
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  const loadBoard = useCallback(() => {
    api<{ leaderboard: ArenaRow[]; runs: ArenaRun[] }>("/arena/runs").then(setBoard).catch(() => {});
  }, []);

  useEffect(() => {
    api<CaseSummary[]>("/cases")
      .then((cs) => {
        setCases(cs);
        setForm((f) => (f.case_id || !cs[0] ? f : { ...f, case_id: cs[0].case_id }));
      })
      .catch((e: ApiError) => setError(e.message));
    api<{ models: string[]; profiles: string[] }>("/arena/models")
      .then((m) => {
        setModels(m.models);
        setProfiles(m.profiles);
      })
      .catch(() => {});
    loadBoard();
    return () => {
      if (timer.current) clearInterval(timer.current);
    };
  }, [loadBoard]);

  const start = async () => {
    setError(null);
    try {
      const { job_id } = await api<{ job_id: string }>("/arena/runs", {
        method: "POST",
        body: JSON.stringify({
          ...form,
          detective_model: form.detective_model || null,
          suspect_model: form.suspect_model || null,
        }),
      });
      setJob({ job_id, status: "queued", progress: [] });
      timer.current = setInterval(async () => {
        try {
          const j = await api<Job>(`/jobs/${job_id}`);
          setJob(j);
          if (j.status === "done" || j.status === "failed") {
            if (timer.current) clearInterval(timer.current);
            loadBoard();
          }
        } catch (e) {
          setError((e as Error).message);
        }
      }, 3000);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const working = job && (job.status === "queued" || job.status === "running");
  const select =
    "rounded-md border border-line bg-noir px-2 py-1.5 text-sm text-paper focus:border-brass/60 focus:outline-none";

  return (
    <main className="mx-auto w-full max-w-5xl px-6 py-14">
      <Link href="/" className="font-typewriter text-sm tracking-widest text-muted hover:text-paper">
        ← WHODUNIT
      </Link>
      <h1 className="mt-4 font-typewriter text-4xl tracking-[0.15em] text-paper">ARENA</h1>
      <p className="mt-2 max-w-2xl text-muted">
        A detective agent plays a whole case against the suspect agents, under the same rules and
        budget you get. Pick a strategy and the models on each side; every game lands on the
        leaderboard, and its replay shows each lie it was told.
      </p>

      <section className="mt-8 rounded-lg border border-line bg-panel p-5">
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="flex flex-col gap-1 text-xs text-muted">
            Case
            <select className={select} value={form.case_id} onChange={(e) => setForm({ ...form, case_id: e.target.value })}>
              {cases.map((c) => (
                <option key={c.case_id} value={c.case_id}>
                  The death of {c.victim}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            Difficulty
            <select
              className={select}
              value={form.difficulty}
              onChange={(e) => setForm({ ...form, difficulty: e.target.value as Difficulty })}
            >
              {["easy", "normal", "hard"].map((d) => (
                <option key={d}>{d}</option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            Detective strategy
            <select className={select} value={form.profile} onChange={(e) => setForm({ ...form, profile: e.target.value })}>
              {profiles.map((p) => (
                <option key={p} value={p}>
                  {p.replace("_", " ")}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            Detective model
            <select
              className={select}
              value={form.detective_model}
              onChange={(e) => setForm({ ...form, detective_model: e.target.value })}
            >
              <option value="">local (free)</option>
              {models.map((m) => (
                <option key={m} value={m}>
                  {short(m)}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            Suspect model
            <select
              className={select}
              value={form.suspect_model}
              onChange={(e) => setForm({ ...form, suspect_model: e.target.value })}
            >
              <option value="">local (free)</option>
              {models.map((m) => (
                <option key={m} value={m}>
                  {short(m)}
                </option>
              ))}
            </select>
          </label>
          <label className="flex flex-col gap-1 text-xs text-muted">
            Games
            <input
              type="number"
              min={1}
              max={8}
              value={form.repeat}
              onChange={(e) => setForm({ ...form, repeat: Math.min(8, Math.max(1, Number(e.target.value) || 1)) })}
              className={select}
            />
          </label>
        </div>
        <div className="mt-4 flex items-center gap-3">
          <button
            onClick={start}
            disabled={Boolean(working) || !form.case_id}
            className="rounded-md bg-brass px-4 py-2 text-sm font-semibold text-ink disabled:opacity-40"
          >
            {working ? "Playing…" : "Start the match"}
          </button>
          <span className="text-xs text-muted">
            A game is about 150 model calls: roughly 10 minutes on the local model. Hosted models
            use your free daily quota.
          </span>
        </div>
        {error && <p className="mt-2 text-sm text-[#e07a74]">{error}</p>}
        {job && (
          <div className="mt-3 text-sm text-muted">
            <ol className="space-y-0.5 font-typewriter text-xs">
              {job.progress.slice(-4).map((line, i) => (
                <li key={`${i}-${line}`}>{line}</li>
              ))}
            </ol>
            {working && (
              <p className="mt-1 flex items-center gap-2">
                The detective is working <Dots />
              </p>
            )}
            {job.status === "failed" && <p className="mt-1 text-[#e07a74]">The match failed: {job.result?.error}</p>}
          </div>
        )}
      </section>

      <h2 className="mt-10 font-typewriter text-sm tracking-widest text-paper uppercase">Leaderboard</h2>
      {!board?.leaderboard.length ? (
        <p className="mt-3 text-sm text-muted">No matches yet.</p>
      ) : (
        <table className="mt-3 w-full text-left text-sm">
          <thead className="text-xs text-muted">
            <tr>
              <th className="py-1.5 font-normal">Detective</th>
              <th className="font-normal">Strategy</th>
              <th className="font-normal">vs suspects</th>
              <th className="font-normal tabular-nums">Games</th>
              <th className="font-normal">Solved</th>
              <th className="font-normal">Full solve</th>
              <th className="font-normal">Score</th>
              <th className="font-normal">Actions</th>
            </tr>
          </thead>
          <tbody className="tabular-nums">
            {board.leaderboard.map((r) => (
              <tr key={`${r.detective_model}-${r.profile}-${r.suspect_model}`} className="border-t border-line">
                <td className="py-2 text-paper">{short(r.detective_model)}</td>
                <td>{r.profile.replace("_", " ")}</td>
                <td>{short(r.suspect_model)}</td>
                <td>{r.runs}</td>
                <td className="text-paper">{Math.round(r.solve_rate * 100)}%</td>
                <td>{Math.round(r.full_solve_rate * 100)}%</td>
                <td>{r.mean_score}</td>
                <td>{r.mean_actions}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {board && board.runs.length > 0 && (
        <>
          <h2 className="mt-10 font-typewriter text-sm tracking-widest text-paper uppercase">Recent games</h2>
          <ul className="mt-3 space-y-2">
            {board.runs.slice(0, 20).map((r) => (
              <li key={r.run_id} className="rounded-md border border-line bg-panel p-3 text-sm">
                <div className="flex items-baseline justify-between gap-3">
                  <span className="text-paper">
                    {short(r.detective_model)} ({r.profile.replace("_", " ")}) vs {short(r.suspect_model)} ·{" "}
                    {r.difficulty}
                  </span>
                  <span className={r.solved ? "text-moss" : "text-[#e07a74]"}>
                    {r.solved ? `solved, ${r.score} pts` : "wrong killer"} · {r.actions_used}/{r.budget}
                  </span>
                </div>
                {r.reasoning && <p className="mt-1 text-xs text-muted italic">“{r.reasoning}”</p>}
                <Link href={`/replay/${r.session_id}`} className="mt-1 inline-block text-xs text-brass underline">
                  Replay with the truth
                </Link>
              </li>
            ))}
          </ul>
        </>
      )}
    </main>
  );
}
