interface CaseMetadataGridProps {
  metadata: {
    citation?: string | null;
    neutralCitation?: string | null;
    court?: string | null;
    year?: number | string | null;
    bench?: string[] | string | null;
    status?: string | null;
  };
}

export default function CaseMetadataGrid({ metadata }: CaseMetadataGridProps) {
  const bench = Array.isArray(metadata.bench)
    ? metadata.bench.join(", ")
    : metadata.bench ?? "—";
  const cells: Array<[string, string]> = [
    ["Citation", metadata.citation ?? "—"],
    ["Neutral Citation", metadata.neutralCitation ?? "—"],
    ["Court", metadata.court ?? "—"],
    ["Year", metadata.year !== null && metadata.year !== undefined ? String(metadata.year) : "—"],
    ["Bench", bench],
    ["Status", metadata.status ?? "—"],
  ];
  return (
    <dl className="case-metadata-grid" aria-label="Case metadata">
      {cells.map(([label, value]) => (
        <div key={label} className="case-metadata-cell">
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
