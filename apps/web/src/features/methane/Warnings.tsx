import type { DetectionDetail } from "../../api/types";
import { labNotes, labWarnings } from "../../lib/warnings";

/** The warnings of one detection with what they mean, then plain facts about the run. */
export function Warnings({ detail }: { detail: DetectionDetail }) {
  const warnings = labWarnings(detail.flags);
  const notes = labNotes(detail);
  if (!warnings.length && !notes.length) return null;
  return (
    <div className="warnings">
      {warnings.length ? (
        <ul className="warning-list" aria-label="Warnings">
          {warnings.map((w) => (
            <li key={w.id}>
              <strong>{w.label}</strong>
              <p>{w.text}</p>
            </li>
          ))}
        </ul>
      ) : null}
      {notes.length ? (
        <ul className="note-list muted" aria-label="Notes">
          {notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}
