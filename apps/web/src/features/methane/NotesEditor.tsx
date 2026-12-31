import { useState } from "react";
import { usePatchDetection } from "../../api/methaneQueries";

/**
 * Notes for one detection. `draft === null` means "unedited — show what is
 * saved", so clearing the box to "" is a real edit (the old `notes || saved`
 * fallback snapped an emptied box back to the stored text).
 */
export function NotesEditor({ detId, saved }: { detId: string; saved: string | null }) {
  const patch = usePatchDetection();
  const [draft, setDraft] = useState<string | null>(null);
  const dirty = draft !== null && draft !== (saved ?? "");

  return (
    <div className="notes-row">
      <textarea
        placeholder="Notes…"
        value={draft ?? saved ?? ""}
        onChange={(e) => setDraft(e.target.value)}
      />
      <button
        className="mini"
        onClick={() =>
          patch.mutate(
            { id: detId, body: { notes: draft ?? "" } },
            { onSuccess: () => setDraft(null) },
          )
        }
        disabled={!dirty || patch.isPending}
      >
        Save note
      </button>
    </div>
  );
}
