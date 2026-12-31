import type { ReactNode } from "react";

/** One titled block of the inspector. */
export function Section({
  title,
  hint,
  children,
}: {
  title: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <section className="cut-insec">
      <div className="cut-insec-head">
        <span>{title}</span>
        {hint ? <span className="mono">{hint}</span> : null}
      </div>
      {children}
    </section>
  );
}
