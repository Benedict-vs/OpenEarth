/** Monte-Carlo Q histogram (ECharts bar, explicit component registration). */
import { BarChart } from "echarts/charts";
import { GridComponent, TooltipComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { useMemo } from "react";
import type { MethaneHistogram } from "../../api/types";
import { histogramOption } from "../../lib/methane";
import { useEChart } from "../../lib/useEChart";

echarts.use([BarChart, GridComponent, TooltipComponent, CanvasRenderer]);

export function McHistogram({ histogram }: { histogram: MethaneHistogram | undefined }) {
  const ref = useEChart(useMemo(() => histogramOption(histogram), [histogram]));
  return <div ref={ref} className="mc-histogram" data-testid="mc-histogram" />;
}
