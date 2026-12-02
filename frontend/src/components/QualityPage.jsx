import { useCallback, useEffect, useState } from "react";
import { api } from "../api.js";
import { Stat } from "./ReviewStep.jsx";

const SECTIONS = [
  { key: "only_in_source", title: "Only in Salesforce" },
  { key: "only_in_target", title: "Only in HubSpot" },
  { key: "field_conflicts", title: "Matched, but fields disagree" },
  { key: "duplicates_source", title: "Likely duplicates in Salesforce" },
  { key: "duplicates_target", title: "Likely duplicates in HubSpot" },
  { key: "format_problems", title: "Format problems" },
];

function Section({ title, sectionKey, rows, total }) {
  if (!total) return null;
  const columns = Object.keys(rows[0]);
  return (
    <>
      <h3>
        {title} ({total}){" "}
        <a className="small" href={api.qualityCsvUrl(sectionKey)}>
          Download CSV
        </a>
      </h3>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c}>{c.replace(/_/g, " ")}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((row, i) => (
              <tr key={i}>
                {columns.map((c) => (
                  <td key={c}>{String(row[c] ?? "")}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export default function QualityPage({ crms }) {
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const allMock = crms.length > 0 && crms.every((c) => c.mode === "mock");

  const load = useCallback(() => {
    api
      .qualityReport()
      .then(setReport)
      .catch((e) => setError(e.message));
  }, []);

  useEffect(load, [load]);

  if (error) return <div className="quality alert">{error}</div>;
  if (!report) return <div className="quality muted">Comparing records…</div>;

  const c = report.counts;
  return (
    <div className="quality panel">
      <h2>Data quality: Salesforce vs HubSpot</h2>
      <p className="notice">
        Read-only. This report only reads from the two CRMs. It never creates, changes or deletes a record in either.
      </p>
      <p className="muted">
        {report.source.records} Salesforce leads ({report.source.mode}) and {report.target.records} HubSpot contacts (
        {report.target.mode}). {report.matched} matched, {report.matched_by_name} of them by last name + company
        because there was no email (similarity of {report.fuzzy_threshold} or more).
      </p>
      {allMock && (
        <div className="row">
          <span className="muted">Both CRMs are mocks.</span>
          <button className="secondary" onClick={() => api.loadDemoData().then(load)}>
            Load mismatched demo records
          </button>
        </div>
      )}

      <div className="stats">
        <Stat label="Only in Salesforce" value={c.only_in_source} />
        <Stat label="Only in HubSpot" value={c.only_in_target} />
        <Stat label="Field conflicts" value={c.field_conflicts} tone={c.field_conflicts ? "bad" : ""} />
        <Stat label="Duplicates (SF)" value={c.duplicates_source} />
        <Stat label="Duplicates (HS)" value={c.duplicates_target} />
        <Stat label="Format problems" value={c.format_problems} />
      </div>

      {SECTIONS.map((s) => (
        <Section key={s.key} title={s.title} sectionKey={s.key} rows={report.sections[s.key]} total={c[s.key]} />
      ))}
    </div>
  );
}
