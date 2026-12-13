import { Suspense } from "react";

import { Board } from "./board";

// With Cache Components, params is a promise: hand it to the client inside Suspense so
// the static shell can prerender while the session id is unknown.
export default function PlayPage({ params }: PageProps<"/play/[id]">) {
  return (
    <Suspense
      fallback={<p className="p-10 text-center font-typewriter text-muted">Opening the case file…</p>}
    >
      <Board params={params} />
    </Suspense>
  );
}
