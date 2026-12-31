import type { NumberRow } from "../../lib/methane";

/** Label/value rows; renders nothing without any. */
export function NumbersTable({ rows }: { rows: NumberRow[] }) {
  if (!rows.length) return null;
  return (
    <table className="numbers-table">
      <tbody>
        {rows.map((row) => (
          <tr key={row.label}>
            <th title={row.hint}>{row.label}</th>
            <td>{row.value}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
