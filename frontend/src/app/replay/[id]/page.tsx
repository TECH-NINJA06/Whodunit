import { Suspense } from "react";

import { Replay } from "./replay";

export default function ReplayPage({ params }: PageProps<"/replay/[id]">) {
  return (
    <Suspense fallback={<p className="p-10 text-center font-typewriter text-muted">Loading the truth…</p>}>
      <Replay params={params} />
    </Suspense>
  );
}
