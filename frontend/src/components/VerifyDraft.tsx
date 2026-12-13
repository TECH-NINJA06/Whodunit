"use client";

import { useEffect, useRef, useState } from "react";

import { type Job, api } from "@/lib/api";

import { Dots } from "./bits";

/** Send a draft to the Verifier: simulated detectives play it, and if their solve rate
 * fits the difficulty band it joins the pool as verified. Runs on the local model, so it
 * is free but slow (about an hour). */
export function VerifyDraft({ caseId, onDone }: { caseId: string; onDone: () => void }) {
  const [job, setJob] = useState<Job | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  useEffect(() => () => {
    if (timer.current) clearInterval(timer.current);
  }, []);

  const start = async () => {
    setError(null);
    try {
      const { job_id } = await api<{ job_id: string }>(`/cases/${caseId}/verify`, {
        method: "POST",
        body: JSON.stringify({}),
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
      }, 5000);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const working = job && (job.status === "queued" || job.status === "running");
  const last = job?.progress.at(-1);
  return (
    <div className="mt-2 text-xs text-ink/70">
      {!job && (
        <button
          onClick={start}
          className="rounded border border-ink/40 px-2 py-0.5 font-typewriter tracking-wider uppercase transition hover:border-ink hover:bg-ink hover:text-paper"
          title="Simulated detectives play the case; about an hour on the local model"
        >
          Verify
        </button>
      )}
      {working && (
        <span className="flex items-center gap-1.5 font-typewriter">
          Verifying {last && last !== "started" ? `: ${last}` : ""} <Dots />
        </span>
      )}
      {job?.status === "failed" && (
        <span className="text-blood">Rejected: {job.result?.reason ?? job.result?.error}</span>
      )}
      {error && <span className="text-blood">{error}</span>}
    </div>
  );
}
