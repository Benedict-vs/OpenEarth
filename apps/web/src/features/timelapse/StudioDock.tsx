import type { ReactNode } from "react";

export type DockTab = "availability" | "renders";

interface Props {
  tab: DockTab;
  onTab: (tab: DockTab) => void;
  availability: ReactNode;
  renders: ReactNode;
}

/** The bottom panel; only the chosen tab is mounted. */
export function StudioDock({ tab, onTab, availability, renders }: Props) {
  return (
    <section className="cut-dock">
      <div className="cut-dock-tabs" role="tablist" aria-label="Dock">
        <button
          role="tab"
          id="dock-tab-availability"
          aria-controls="dock-panel"
          aria-selected={tab === "availability"}
          className={tab === "availability" ? "sel" : ""}
          onClick={() => onTab("availability")}
        >
          Availability
        </button>
        <button
          role="tab"
          id="dock-tab-renders"
          aria-controls="dock-panel"
          aria-selected={tab === "renders"}
          className={tab === "renders" ? "sel" : ""}
          onClick={() => onTab("renders")}
        >
          Renders
        </button>
      </div>
      <div
        className="cut-dock-body"
        role="tabpanel"
        id="dock-panel"
        aria-labelledby={tab === "availability" ? "dock-tab-availability" : "dock-tab-renders"}
      >
        {tab === "availability" ? availability : renders}
      </div>
    </section>
  );
}
