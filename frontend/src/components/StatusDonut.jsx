import { useMemo, useState } from 'react';
import { Cell, Pie, PieChart, ResponsiveContainer, Tooltip } from 'recharts';

import { STATUS_META } from '../utils/constants';
import { ChartTooltip } from './ChartTooltip';

export function StatusDonut({ data = [], total = 0 }) {
  const [hoveredStatus, setHoveredStatus] = useState(null);
  const safeData = total
    ? data
    : [{ status: 'EMPTY', count: 1, label: 'No entries yet' }];
  const displayData = useMemo(
    () =>
      safeData.map((item) => ({
        ...item,
        label: STATUS_META[item.status]?.label || item.label || item.status,
        percent:
          total && item.status !== 'EMPTY'
            ? Math.round((item.count / total) * 100)
            : 0,
      })),
    [safeData, total],
  );

  const counts = useMemo(() => {
    const map = { MEMBER: 0, VISITOR: 0, UNKNOWN: 0, ENROLLED: 0 };
    data.forEach((item) => {
      if (item.status in map) map[item.status] = item.count || 0;
    });
    return map;
  }, [data]);

  const granted = counts.MEMBER + counts.VISITOR;
  const denied = counts.UNKNOWN;
  const grantedPercent = total ? Math.round((granted / total) * 100) : 0;
  const deniedPercent = total ? Math.round((denied / total) * 100) : 0;
  const hoveredItem = displayData.find(
    (item) => item.status === hoveredStatus && item.status !== 'EMPTY',
  );

  return (
    <div className="donut-layout">
      <div className="donut-chart">
        <ResponsiveContainer width="100%" height="100%">
          <PieChart>
            <Pie
              data={displayData}
              dataKey="count"
              nameKey="label"
              innerRadius="68%"
              outerRadius="94%"
              paddingAngle={total ? 4 : 0}
              cornerRadius={8}
              stroke="none"
              onMouseEnter={(_, index) => {
                const entry = displayData[index];
                if (entry && entry.status !== 'EMPTY') setHoveredStatus(entry.status);
              }}
              onMouseLeave={() => setHoveredStatus(null)}
            >
              {displayData.map((entry) => (
                <Cell
                  key={entry.status}
                  fill={
                    entry.status === 'EMPTY'
                      ? '#e8edf5'
                      : STATUS_META[entry.status]?.color || '#cbd5e1'
                  }
                  opacity={
                    hoveredStatus &&
                    entry.status !== 'EMPTY' &&
                    hoveredStatus !== entry.status
                      ? 0.3
                      : 1
                  }
                  style={{ transition: 'opacity 0.18s ease', outline: 'none' }}
                />
              ))}
            </Pie>
            {total ? (
              <Tooltip
                content={<ChartTooltip showShare />}
                cursor={false}
              />
            ) : null}
          </PieChart>
        </ResponsiveContainer>
        <div className="donut-center">
          <strong>{hoveredItem ? hoveredItem.count : total}</strong>
          <span>
            {hoveredItem
              ? `${hoveredItem.label} · ${hoveredItem.percent}%`
              : 'today'}
          </span>
        </div>
      </div>

      <div className="donut-mix-summary">
        <div className="mix-stat mix-granted">
          <span>Access granted</span>
          <strong>{granted}</strong>
          <small>{grantedPercent}% of today</small>
          <div className="mix-track">
            <span style={{ width: `${grantedPercent}%` }} />
          </div>
        </div>
        <div className="mix-stat mix-denied">
          <span>Unknown / denied</span>
          <strong>{denied}</strong>
          <small>{deniedPercent}% of today</small>
          <div className="mix-track">
            <span style={{ width: `${deniedPercent}%` }} />
          </div>
        </div>
      </div>

      <ul className="donut-legend">
        {data.map((item) => {
          const meta = STATUS_META[item.status];
          const percent = total ? Math.round((item.count / total) * 100) : 0;
          const active = hoveredStatus === item.status;
          return (
            <li
              key={item.status}
              className={`donut-legend-row ${active ? 'is-active' : ''}`}
            >
              <button
                type="button"
                className="donut-legend-button"
                onMouseEnter={() => setHoveredStatus(item.status)}
                onMouseLeave={() => setHoveredStatus(null)}
                onFocus={() => setHoveredStatus(item.status)}
                onBlur={() => setHoveredStatus(null)}
                onClick={() =>
                  setHoveredStatus((current) =>
                    current === item.status ? null : item.status,
                  )
                }
              >
                <span className="legend-dot" style={{ background: meta.color }} />
                <span className="legend-copy">
                  <span className="legend-label">{meta.label}</span>
                  <small>{meta.description}</small>
                </span>
                <span className="legend-value">
                  <strong>{item.count}</strong>
                  <em>{percent}%</em>
                </span>
              </button>
              <div className="legend-bar" aria-hidden="true">
                <span
                  style={{ width: `${percent}%`, background: meta.color }}
                />
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
