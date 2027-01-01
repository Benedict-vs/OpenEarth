import { Fragment } from "react";
import type { NumberRow } from "../../lib/methane";

/** Label/value rows; renders nothing without any. */
export function NumbersTable({ rows }: { rows: NumberRow[] }) {
  if (!rows.length) return null;
  return (
    <table className="numbers-table">
      <tbody>
        {rows.map((row) => (
          <Fragment key={row.label}>
            <tr>
              <th title={row.hint}>{row.label}</th>
              <td>{row.value}</td>
            </tr>
            {row.note ? (
              <tr className="row-note">
                <td colSpan={2}>{row.note}</td>
              </tr>
            ) : null}
          </Fragment>
        ))}
      </tbody>
    </table>
  );
}
