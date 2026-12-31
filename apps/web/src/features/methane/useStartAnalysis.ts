import { useQueryClient } from "@tanstack/react-query";
import { submitAnalyze } from "../../api/methaneQueries";
import { subscribeJob } from "../../api/sse";
import type { AnalyzeRequest } from "../../api/types";
import { describeApiError } from "../../lib/apiError";
import { isStillOnSite, useMethaneStore } from "../../stores/methaneStore";

/**
 * Submits an analysis and mirrors its progress into the Lab's shared job line; a
 * finished run refreshes the feed and opens its detection. The job line says "running"
 * from the click on, so that nothing can start a second run while the submit is on its
 * way. Rejects when the submit itself is refused.
 */
export function useStartAnalysis() {
  const qc = useQueryClient();
  const setJob = useMethaneStore((s) => s.setJob);
  const selectDetection = useMethaneStore((s) => s.selectDetection);

  return async (
    body: AnalyzeRequest,
    queuedMessage: string,
    /** Called once the job has ended, well or badly. */
    onSettled?: () => void,
  ): Promise<void> => {
    const siteAtSubmit = useMethaneStore.getState().selectedSite?.id ?? null;
    const queued = { step: 0, total: 7, message: queuedMessage, status: "running" } as const;
    setJob({ jobId: "", ...queued });
    let jobId: string;
    try {
      jobId = (await submitAnalyze(body)).job_id;
    } catch (err) {
      const detail = describeApiError(err);
      setJob({ jobId: "", step: 0, total: 7, message: detail, status: "error", detail });
      throw err;
    }
    setJob({ jobId, ...queued });
    subscribeJob(jobId, {
      onProgress: (d) =>
        setJob({ jobId, step: d.done, total: d.total, message: d.message, status: "running" }),
      onDone: (d) => {
        setJob({ jobId, step: 7, total: 7, message: "Done", status: "done" });
        const detId = (d.result as { detection_id?: string }).detection_id;
        if (detId && isStillOnSite(siteAtSubmit)) selectDetection(detId);
        void qc.invalidateQueries({ queryKey: ["methane", "detections"] });
        onSettled?.();
      },
      onError: ({ detail }) => {
        setJob({ jobId, step: 0, total: 7, message: detail, status: "error", detail });
        onSettled?.();
      },
    });
  };
}
