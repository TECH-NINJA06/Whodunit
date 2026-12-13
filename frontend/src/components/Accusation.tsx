"use client";

import { AnimatePresence, motion } from "framer-motion";
import Link from "next/link";
import { useState } from "react";

import { type AccusationResult, type Opening, api } from "@/lib/api";

function Choice({
  name,
  options,
  value,
  onChange,
  label,
}: {
  name: string;
  options: { value: string; label: string }[];
  value: string;
  onChange: (v: string) => void;
  label: string;
}) {
  return (
    <fieldset>
      <legend className="mb-2 font-typewriter text-xs tracking-widest text-muted uppercase">
        {label}
      </legend>
      <div className="grid gap-1.5">
        {options.map((o) => (
          <label
            key={o.value}
            className={`cursor-pointer rounded-md border px-3 py-2 text-sm transition ${
              value === o.value
                ? "border-brass bg-brass/10 text-paper"
                : "border-line text-paper/80 hover:border-paper/30"
            }`}
          >
            <input
              type="radio"
              name={name}
              value={o.value}
              checked={value === o.value}
              onChange={() => onChange(o.value)}
              className="sr-only"
            />
            {o.label}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

export function AccuseDialog({
  opening,
  open,
  onClose,
  onAccuse,
}: {
  opening: Opening;
  open: boolean;
  onClose: () => void;
  onAccuse: (killer: string, method: string, motive: string) => Promise<void>;
}) {
  const [killer, setKiller] = useState("");
  const [method, setMethod] = useState("");
  const [motive, setMotive] = useState("");
  const [sending, setSending] = useState(false);
  const opts = opening.accusation_options;
  const nameOf = (id: string) => opening.suspects.find((s) => s.id === id)?.name ?? id;

  return (
    <AnimatePresence>
      {open && (
        <motion.div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          onClick={onClose}
        >
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-label="Make your accusation"
            className="scroll-thin max-h-[90vh] w-full max-w-3xl overflow-y-auto rounded-lg border border-line bg-panel p-6"
            initial={{ y: 20, opacity: 0 }}
            animate={{ y: 0, opacity: 1 }}
            exit={{ y: 20, opacity: 0 }}
            onClick={(e) => e.stopPropagation()}
          >
            <h2 className="font-typewriter text-2xl text-paper">J&apos;accuse</h2>
            <p className="mt-1 text-sm text-muted">
              Name the killer, the method and the motive. This ends the case: a wrong killer scores
              nothing.
            </p>
            <div className="mt-5 grid gap-5 md:grid-cols-3">
              <Choice
                name="killer"
                label="The killer"
                value={killer}
                onChange={setKiller}
                options={opts.suspects.map((s) => ({ value: s, label: nameOf(s) }))}
              />
              <Choice
                name="method"
                label="The method"
                value={method}
                onChange={setMethod}
                options={opts.methods.map((m) => ({ value: m, label: m }))}
              />
              <Choice
                name="motive"
                label="The motive"
                value={motive}
                onChange={setMotive}
                options={opts.motives.map((m) => ({ value: m, label: m }))}
              />
            </div>
            <div className="mt-6 flex justify-end gap-2">
              <button onClick={onClose} className="rounded-md px-4 py-2 text-sm text-muted hover:text-paper">
                Not yet
              </button>
              <button
                disabled={!killer || !method || !motive || sending}
                onClick={async () => {
                  setSending(true);
                  await onAccuse(killer, method, motive);
                  setSending(false);
                }}
                className="rounded-md bg-blood px-5 py-2 text-sm font-semibold text-paper transition hover:brightness-110 disabled:opacity-40"
              >
                {sending ? "Accusing…" : "Accuse"}
              </button>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}

export function ResultPanel({
  sessionId,
  opening,
  result,
}: {
  sessionId: string;
  opening: Opening;
  result: AccusationResult;
}) {
  const s = result.score;
  const nameOf = (id: string) => opening.suspects.find((p) => p.id === id)?.name ?? id;
  const rows: [string, boolean, number, number][] = [
    ["Killer", s.killer_correct, s.killer_points, 60],
    ["Method", s.method_correct, s.method_points, 20],
    ["Motive", s.motive_correct, s.motive_points, 20],
  ];
  return (
    <div className="mx-auto w-full max-w-3xl space-y-6 p-6">
      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        className="paper rounded-lg p-6 shadow-xl shadow-black/50"
      >
        <p className="font-typewriter text-xs tracking-widest text-ink/60 uppercase">Case closed</p>
        <h1 className="mt-1 font-typewriter text-3xl">
          {s.killer_correct ? "You caught the killer." : "The killer walks free."}
        </h1>
        <p className="mt-3 text-ink/80">
          It was <strong>{nameOf(result.truth.killer_id)}</strong>: {result.truth.method},{" "}
          {result.truth.motive}.
        </p>
        <table className="mt-5 w-full text-sm">
          <tbody>
            {rows.map(([label, ok, pts, max]) => (
              <tr key={label} className="border-t border-ink/15">
                <td className="py-1.5">{label}</td>
                <td className={ok ? "text-moss" : "text-blood"}>{ok ? "correct" : "wrong"}</td>
                <td className="text-right tabular-nums">
                  {pts}/{max}
                </td>
              </tr>
            ))}
            <tr className="border-t border-ink/15">
              <td className="py-1.5">Unused actions</td>
              <td />
              <td className="text-right tabular-nums">+{s.efficiency_bonus}</td>
            </tr>
            <tr className="border-t-2 border-ink/40 font-typewriter text-lg">
              <td className="py-2">Score</td>
              <td />
              <td className="text-right tabular-nums">{s.total}</td>
            </tr>
          </tbody>
        </table>
        <Link
          href={`/replay/${sessionId}`}
          className="mt-4 inline-block font-semibold text-ink underline underline-offset-4"
        >
          See what really happened →
        </Link>
      </motion.div>
      <RatingForm sessionId={sessionId} />
    </div>
  );
}

function RatingForm({ sessionId }: { sessionId: string }) {
  const [fun, setFun] = useState(0);
  const [fair, setFair] = useState<boolean | null>(null);
  const [comment, setComment] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "done" | "error">("idle");

  if (state === "done") {
    return <p className="text-center text-muted">Thank you. Your rating was recorded.</p>;
  }
  return (
    <form
      className="rounded-lg border border-line bg-panel p-5"
      onSubmit={async (e) => {
        e.preventDefault();
        setState("sending");
        try {
          await api(`/sessions/${sessionId}/rating`, {
            method: "POST",
            body: JSON.stringify({ fun, fair, comment }),
          });
          setState("done");
        } catch {
          setState("error");
        }
      }}
    >
      <h2 className="font-typewriter text-lg text-paper">How was it?</h2>
      <div className="mt-3 flex items-center gap-2">
        <span className="w-28 text-sm text-muted">Fun</span>
        {[1, 2, 3, 4, 5].map((n) => (
          <button
            type="button"
            key={n}
            onClick={() => setFun(n)}
            aria-label={`${n} of 5`}
            className={`h-9 w-9 rounded-md border text-sm transition ${
              fun >= n ? "border-brass bg-brass text-ink" : "border-line text-paper hover:border-brass/60"
            }`}
          >
            {n}
          </button>
        ))}
      </div>
      <div className="mt-3 flex items-center gap-2">
        <span className="w-28 text-sm text-muted">Did it feel fair?</span>
        {[
          ["Yes", true],
          ["No", false],
        ].map(([label, value]) => (
          <button
            type="button"
            key={String(label)}
            onClick={() => setFair(value as boolean)}
            className={`rounded-md border px-4 py-1.5 text-sm transition ${
              fair === value ? "border-brass bg-brass text-ink" : "border-line text-paper hover:border-brass/60"
            }`}
          >
            {label as string}
          </button>
        ))}
      </div>
      <textarea
        value={comment}
        onChange={(e) => setComment(e.target.value)}
        maxLength={2000}
        placeholder="Anything that felt unfair, confusing, or great? (optional)"
        className="mt-3 h-20 w-full rounded-md border border-line bg-noir p-2 text-sm text-paper placeholder:text-muted/70"
      />
      <div className="mt-2 flex items-center justify-end gap-3">
        {state === "error" && <span className="text-sm text-[#e07a74]">Could not save. Try again.</span>}
        <button
          type="submit"
          disabled={!fun || fair === null || state === "sending"}
          className="rounded-md bg-brass px-4 py-2 text-sm font-semibold text-ink disabled:opacity-40"
        >
          Submit rating
        </button>
      </div>
    </form>
  );
}
