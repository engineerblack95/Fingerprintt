import { useMemo, useState } from 'react';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';

import { ChartTooltip } from './ChartTooltip';

function hourLabel(hour) {
  if (hour === null || hour === undefined) return '—';
  const suffix = hour >= 12 ? 'PM' : 'AM';
  const base = hour % 12 || 12;
  return `${base}:00 ${suffix}`;
}

export function HourlyChart({ data = [] }) {
  const currentHour = new Date().getHours();
  const [selectedHour, setSelectedHour] = useState(null);

  const insights = useMemo(() => {
    let total = 0;
    let peak = null;
    let activeHours = 0;
    data.forEach((row) => {
      total += row.count || 0;
      if (row.count > 0) activeHours += 1;
      if (!peak || row.count > peak.count) peak = row;
    });
    return {
      total,
      peak: peak && peak.count > 0 ? peak : null,
      activeHours,
    };
  }, [data]);

  const selectedCount =
    selectedHour === null
      ? null
      : data.find((row) => row.hour === selectedHour)?.count ?? 0;

  const handleChartClick = (state) => {
    const payload = state?.activePayload?.[0]?.payload;
    if (payload) {
      setSelectedHour((current) =>
        current === payload.hour ? null : payload.hour,
      );
    }
  };

  return (
    <div className="hourly-chart">
      <div className="chart-insights chart-insights-compact">
        <div className="chart-insight chart-insight-indigo">
          <span>Entries today</span>
          <strong>{insights.total}</strong>
          <small>{insights.activeHours} active hour{insights.activeHours === 1 ? '' : 's'}</small>
        </div>
        <div className="chart-insight chart-insight-green">
          <span>Peak hour</span>
          <strong>{insights.peak ? hourLabel(insights.peak.hour) : '—'}</strong>
          <small>
            {insights.peak ? `${insights.peak.count} entries` : 'No entries yet'}
          </small>
        </div>
        <div className="chart-insight chart-insight-amber">
          <span>{selectedHour === null ? 'Tip' : `Selected ${hourLabel(selectedHour)}`}</span>
          <strong>
            {selectedHour === null
              ? 'Click a bar'
              : `${selectedCount} entries`}
          </strong>
          <small>
            {selectedHour === null
              ? 'Inspect any hour'
              : 'Click again to clear'}
          </small>
        </div>
      </div>
      <div className="chart-wrap chart-wrap-sm">
        <ResponsiveContainer width="100%" height="100%">
          <BarChart
            data={data}
            margin={{ top: 10, right: 8, left: -20, bottom: 0 }}
            onClick={handleChartClick}
          >
            <defs>
              <linearGradient id="hourBarIdle" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#a5b4fc" />
                <stop offset="100%" stopColor="#e0e7ff" />
              </linearGradient>
              <linearGradient id="hourBarPeak" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#4f46e5" />
                <stop offset="100%" stopColor="#818cf8" />
              </linearGradient>
              <linearGradient id="hourBarNow" x1="0" y1="0" x2="0" y2="1">
                <stop offset="0%" stopColor="#16a34a" />
                <stop offset="100%" stopColor="#86efac" />
              </linearGradient>
            </defs>
            <CartesianGrid strokeDasharray="4 7" vertical={false} stroke="#e9eef6" />
            <XAxis
              dataKey="hour"
              tickFormatter={(hour) => `${hour}:00`}
              interval={3}
              tickLine={false}
              axisLine={false}
              tick={{ fill: '#94a3b8', fontSize: 10, fontWeight: 600 }}
              dy={6}
            />
            <YAxis
              allowDecimals={false}
              tickLine={false}
              axisLine={false}
              width={34}
              tick={{ fill: '#94a3b8', fontSize: 10 }}
            />
            <Tooltip
              content={
                <ChartTooltip
                  labelFormatter={(hour) => `${hourLabel(hour)} – ${hour}:59`}
                />
              }
              cursor={{ fill: 'rgba(99, 102, 241, 0.08)' }}
            />
            <Bar
              dataKey="count"
              name="Entries"
              radius={[6, 6, 0, 0]}
              maxBarSize={18}
              style={{ cursor: 'pointer' }}
            >
              {data.map((entry) => {
                const isSelected = selectedHour === entry.hour;
                const isPeak =
                  insights.peak && entry.hour === insights.peak.hour && entry.count > 0;
                const fill = isSelected
                  ? '#d97706'
                  : isPeak
                    ? 'url(#hourBarPeak)'
                    : entry.hour === currentHour
                      ? 'url(#hourBarNow)'
                      : 'url(#hourBarIdle)';
                return <Cell key={entry.hour} fill={fill} />;
              })}
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}
