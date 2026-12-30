import { useMemo, useState } from 'react';
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';

import { CHART_COLORS } from '../utils/constants';
import { ChartTooltip } from './ChartTooltip';

const SERIES = [
  { key: 'members', label: 'Members', color: CHART_COLORS.members, gradient: 'gradMembers' },
  { key: 'visitors', label: 'Visitors', color: CHART_COLORS.visitors, gradient: 'gradVisitors' },
  { key: 'unknowns', label: 'Unknowns', color: CHART_COLORS.unknowns, gradient: 'gradUnknowns' },
];

function parseDate(value) {
  return new Date(`${value}T00:00:00`);
}

function dayLabel(value) {
  const date = parseDate(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, { weekday: 'short' }).format(date);
}

function fullDayLabel(value) {
  const date = parseDate(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    weekday: 'long',
    month: 'short',
    day: 'numeric',
  }).format(date);
}

function rowTotal(row) {
  return Number(row?.total ?? (row?.members || 0) + (row?.visitors || 0) + (row?.unknowns || 0));
}

export function TrafficChart({ data = [] }) {
  const [visible, setVisible] = useState({
    members: true,
    visitors: true,
    unknowns: true,
  });
  const [mode, setMode] = useState('stacked');

  const insights = useMemo(() => {
    const totals = { members: 0, visitors: 0, unknowns: 0 };
    let grandTotal = 0;
    let peak = null;
    data.forEach((row) => {
      const total = rowTotal(row);
      grandTotal += total;
      totals.members += Number(row.members || 0);
      totals.visitors += Number(row.visitors || 0);
      totals.unknowns += Number(row.unknowns || 0);
      if (!peak || total > rowTotal(peak)) peak = row;
    });
    return {
      totals,
      grandTotal,
      average: data.length ? grandTotal / data.length : 0,
      peak,
      peakTotal: peak ? rowTotal(peak) : 0,
    };
  }, [data]);

  const toggleSeries = (key) => {
    setVisible((current) => ({ ...current, [key]: !current[key] }));
  };

  const anyVisible = SERIES.some((series) => visible[series.key]);

  return (
    <div className="traffic-chart">
      <div className="chart-insights">
        <div className="chart-insight chart-insight-indigo">
          <span>7-day entries</span>
          <strong>{insights.grandTotal.toLocaleString()}</strong>
          <small>{insights.average.toFixed(1)} avg / day</small>
        </div>
        <div className="chart-insight chart-insight-green">
          <span>Busiest day</span>
          <strong>
            {insights.peak && insights.peakTotal
              ? fullDayLabel(insights.peak.date).split(',')[0]
              : '—'}
          </strong>
          <small>
            {insights.peak && insights.peakTotal
              ? `${insights.peakTotal} entries`
              : 'No movement yet'}
          </small>
        </div>
        <div className="chart-insight chart-insight-red">
          <span>Unknown alerts</span>
          <strong>{insights.totals.unknowns.toLocaleString()}</strong>
          <small>
            {insights.grandTotal
              ? `${Math.round((insights.totals.unknowns / insights.grandTotal) * 100)}% of traffic`
              : 'All clear'}
          </small>
        </div>
      </div>

      <div className="chart-series-bar">
        <div className="chart-series-toggles" role="group" aria-label="Toggle traffic series">
          {SERIES.map((series) => {
            const active = visible[series.key];
            return (
              <button
                key={series.key}
                type="button"
                className={`chart-series-toggle ${active ? 'is-active' : ''}`}
                onClick={() => toggleSeries(series.key)}
                aria-pressed={active}
                title={`${active ? 'Hide' : 'Show'} ${series.label.toLowerCase()}`}
              >
                <i style={{ background: series.color }} />
                <span>{series.label}</span>
                <strong>{insights.totals[series.key]}</strong>
              </button>
            );
          })}
        </div>
        <div className="chart-mode-toggle" role="group" aria-label="Chart layout">
          <button
            type="button"
            className={mode === 'stacked' ? 'is-active' : ''}
            onClick={() => setMode('stacked')}
          >
            Stacked
          </button>
          <button
            type="button"
            className={mode === 'separate' ? 'is-active' : ''}
            onClick={() => setMode('separate')}
          >
            Separate
          </button>
        </div>
      </div>

      <div className="chart-wrap chart-wrap-lg chart-wrap-traffic">
        {anyVisible ? (
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={data} margin={{ top: 12, right: 12, left: -16, bottom: 0 }}>
              <defs>
                <linearGradient id="gradMembers" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={CHART_COLORS.members} stopOpacity={0.42} />
                  <stop offset="100%" stopColor={CHART_COLORS.members} stopOpacity={0.03} />
                </linearGradient>
                <linearGradient id="gradVisitors" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={CHART_COLORS.visitors} stopOpacity={0.4} />
                  <stop offset="100%" stopColor={CHART_COLORS.visitors} stopOpacity={0.03} />
                </linearGradient>
                <linearGradient id="gradUnknowns" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor={CHART_COLORS.unknowns} stopOpacity={0.36} />
                  <stop offset="100%" stopColor={CHART_COLORS.unknowns} stopOpacity={0.03} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="4 7" vertical={false} stroke="#e9eef6" />
              <XAxis
                dataKey="date"
                tickFormatter={dayLabel}
                tickLine={false}
                axisLine={false}
                tick={{ fill: '#94a3b8', fontSize: 11, fontWeight: 600 }}
                dy={8}
              />
              <YAxis
                allowDecimals={false}
                tickLine={false}
                axisLine={false}
                width={38}
                tick={{ fill: '#94a3b8', fontSize: 11 }}
              />
              <Tooltip
                content={
                  <ChartTooltip
                    labelFormatter={(value) => fullDayLabel(value)}
                    showTotal
                  />
                }
                cursor={{ stroke: '#cbd5e1', strokeDasharray: '4 4' }}
              />
              {SERIES.map((series) =>
                visible[series.key] ? (
                  <Area
                    key={series.key}
                    type="monotone"
                    dataKey={series.key}
                    name={series.label}
                    stackId={mode === 'stacked' ? 'traffic' : undefined}
                    stroke={series.color}
                    strokeWidth={2.6}
                    fill={`url(#${series.gradient})`}
                    fillOpacity={mode === 'separate' ? 0.55 : 1}
                    dot={false}
                    activeDot={{
                      r: 5,
                      strokeWidth: 2,
                      stroke: '#ffffff',
                      fill: series.color,
                    }}
                  />
                ) : null,
              )}
            </AreaChart>
          </ResponsiveContainer>
        ) : (
          <div className="chart-empty-overlay">
            All series are hidden. Click a series chip above to bring it back.
          </div>
        )}
      </div>
    </div>
  );
}
