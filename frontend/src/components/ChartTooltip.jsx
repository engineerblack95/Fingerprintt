export function ChartTooltip({
  active,
  payload,
  label,
  labelFormatter,
  showTotal = false,
  showShare = false,
}) {
  if (!active || !payload?.length) return null;
  const rows = payload.filter((item) => item.value !== undefined && item.value !== null);
  if (!rows.length) return null;
  const total = rows.reduce((sum, item) => sum + (Number(item.value) || 0), 0);

  return (
    <div className="chart-tooltip">
      {(labelFormatter ? labelFormatter(label) : label) ? (
        <div className="chart-tooltip-label">
          {labelFormatter ? labelFormatter(label) : label}
        </div>
      ) : null}
      {rows.map((item) => {
        const value = Number(item.value) || 0;
        const percent =
          item.payload?.percent ??
          (total ? Math.round((value / total) * 100) : 0);
        const dotColor =
          item.color ||
          item.payload?.fill ||
          item.fill ||
          item.payload?.payload?.fill;
        return (
          <div className="chart-tooltip-row" key={`${item.dataKey}-${item.name}`}>
            <span
              className="chart-tooltip-dot"
              style={{ background: dotColor || '#94a3b8' }}
            />
            <span className="chart-tooltip-name">
              {item.name || item.payload?.label || item.dataKey}
            </span>
            <strong>{value}</strong>
            {showShare || rows.length > 1 ? <em>{percent}%</em> : null}
          </div>
        );
      })}
      {showTotal && rows.length > 1 ? (
        <div className="chart-tooltip-total">
          <span>Total</span>
          <strong>{total}</strong>
        </div>
      ) : null}
    </div>
  );
}
