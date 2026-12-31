import { activePreset, PRESETS, presetModifiesPixels } from "../../../lib/presets";
import { useTimelapseStore } from "../../../stores/timelapseStore";
import { Section } from "./Section";

/** The preset cards; a preset is a patch of the form. */
export function LookSection({ productIsRgb }: { productIsRgb: boolean }) {
  const form = useTimelapseStore((s) => s.form);
  const setForm = useTimelapseStore((s) => s.setForm);
  const active = activePreset(form);

  return (
    <Section title="Look" hint="preset">
      <div className="cut-presets" role="group" aria-label="Presets">
        {PRESETS.map((p) => {
          const blocked = !productIsRgb && presetModifiesPixels(p);
          return (
            <button
              key={p.id}
              type="button"
              className="cut-preset"
              aria-pressed={active?.id === p.id}
              disabled={blocked}
              title={
                blocked ? "Needs an RGB product — this look grades or fills pixels" : p.tagline
              }
              onClick={() => setForm(p.patch)}
            >
              <span className="cut-preset-head">
                <span className="cut-preset-glyph" aria-hidden>
                  {p.glyph}
                </span>
                <strong>{p.name}</strong>
              </span>
              <span className="cut-preset-tag">{p.tagline}</span>
              <span className="cut-preset-policy">{p.policy}</span>
              <span className="cut-preset-chips">
                {p.chips.map((c) => (
                  <span key={c} className="chip on">
                    {c}
                  </span>
                ))}
              </span>
            </button>
          );
        })}
      </div>
      <p className="cut-note muted">
        {active ? `${active.name} — every value below is still editable.` : "Custom recipe."}
      </p>
    </Section>
  );
}
