"use client";

import { AnimatePresence, motion } from "framer-motion";
import { useEffect, useRef, useState } from "react";

import { type Job, api } from "@/lib/api";

import { Dots } from "./bits";

/** Ask the Director for a brand-new case and follow its progress. */
export function Commission({ onDone }: { onDone: () => void }) {
  const [theme, setTheme] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearInterval(timer.current);
  }, []);

  const start = async () => {
    setError(null);
    try {
      const { job_id } = await api<{ job_id: string }>("/cases/generate", {
        method: "POST",
        body: JSON.stringify({ theme: theme.trim() || null }),
      });
      setJob({ job_id, status: "queued", progress: [] });
      timer.current = setInterval(async () => {
        try {
          const j = await api<Job>(`/jobs/${job_id}`);
          setJob(j);
          if (j.status === "done" || j.status === "failed") {
            if (timer.current) clearInterval(timer.current);
            if (j.status === "done") onDone();
          }
        } catch (e) {
          setError((e as Error).message);
        }
      }, 2000);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const working = job && (job.status === "queued" || job.status === "running");
  return (
    <section className="mt-10 rounded-lg border border-line bg-panel p-5">
      <h2 className="font-typewriter text-sm tracking-widest text-paper uppercase">
        Commission a new case
      </h2>
      <p className="mt-1 text-sm text-muted">
        The Director writes a fresh mystery: cast, house, timeline, clues and every suspect&apos;s
        lie, each checked before the next is written. It takes a few minutes. New cases are drafts
        until the Verifier signs them off.
      </p>
      <div className="mt-3 flex gap-2">
        <input
          value={theme}
          onChange={(e) => setTheme(e.target.value)}
          disabled={Boolean(working)}
          maxLength={300}
          placeholder="Optional theme, e.g. a snowbound ski lodge in the 1950s"
          className="min-w-0 flex-1 rounded-md border border-line bg-noir px-3 py-2 text-sm text-paper placeholder:text-muted/70 focus:border-brass/60 focus:outline-none"
        />
        <button
          onClick={start}
          disabled={Boolean(working)}
          className="rounded-md bg-brass px-4 py-2 text-sm font-semibold text-ink disabled:opacity-40"
        >
          {working ? "Writing…" : "Commission"}
        </button>
      </div>
      {error && <p className="mt-2 text-sm text-[#e07a74]">{error}</p>}
      <AnimatePresence>
        {job && (
          <motion.div
            initial={{ opacity: 0, height: 0 }}
            animate={{ opacity: 1, height: "auto" }}
            className="mt-3 overflow-hidden text-sm"
          >
            <ol className="space-y-0.5 font-typewriter text-xs text-muted">
              {job.progress.slice(-6).map((line, i) => (
                <li key={`${i}-${line}`}>{line}</li>
              ))}
            </ol>
            {working && (
              <p className="mt-2 flex items-center gap-2 text-muted">
                The Director is writing <Dots />
              </p>
            )}
            {job.status === "done" && (
              <p className="mt-2 text-moss">
                Done in {job.result?.elapsed_s}s: the new case is in the list above.
              </p>
            )}
            {job.status === "failed" && (
              <p className="mt-2 text-[#e07a74]">
                The Director could not finish this one: {job.result?.error}
              </p>
            )}
          </motion.div>
        )}
      </AnimatePresence>
    </section>
  );
}
