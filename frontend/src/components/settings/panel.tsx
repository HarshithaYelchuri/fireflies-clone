import type { ReactNode } from "react";

/** A titled card used by the settings pages. */
export function Panel({ title, description, children }: { title: string; description: ReactNode; children: ReactNode }) {
  return (
    <div className="rounded-xl border bg-white shadow-xs">
      <div className="border-b px-6 py-4">
        <h2 className="text-base font-semibold text-gray-900">{title}</h2>
        <p className="mt-0.5 text-sm text-gray-500">{description}</p>
      </div>
      <div className="px-6 py-5">{children}</div>
    </div>
  );
}
