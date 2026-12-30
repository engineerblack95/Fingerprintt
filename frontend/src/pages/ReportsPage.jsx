import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  BarChart3,
  CalendarDays,
  CalendarRange,
  Download,
  FileSpreadsheet,
  FileText,
  Fingerprint,
  Info,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldAlert,
  ShieldCheck,
  UserCheck,
  Users,
  X,
} from 'lucide-react';

import { devicesApi, getErrorMessage, logsApi } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { STATUS_META } from '../utils/constants';
import { formatDateTime, timeAgo } from '../utils/format';
import { PageHeader } from '../components/PageHeader';
import { ErrorBanner } from '../components/ErrorBanner';
import { StatusBadge } from '../components/Badges';
import { EmptyState } from '../components/EmptyState';
import { Skeleton } from '../components/Loader';

const EMPTY_FILTERS = {
  status: '',
  dateFrom: '',
  dateTo: '',
  device: '',
  search: '',
};

const STATUS_OPTIONS = [
  { value: '', label: 'All activity' },
  { value: 'MEMBER', label: 'Members — access granted' },
  { value: 'VISITOR', label: 'Visitors — access granted' },
  { value: 'UNKNOWN', label: 'Unknown / intruder — denied' },
  { value: 'ENROLLED', label: 'Fingerprint enrollments' },
];

const DATE_PRESETS = [
  { key: 'today', label: 'Today' },
  { key: '7d', label: 'Last 7 days' },
  { key: '30d', label: 'Last 30 days' },
  { key: 'month', label: 'This month' },
  { key: 'all', label: 'All time' },
];

function formatDateInput(date) {
  const pad = (value) => String(value).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function presetRange(key) {
  const today = new Date();
  if (key === 'today') {
    const value = formatDateInput(today);
    return { dateFrom: value, dateTo: value };
  }
  if (key === '7d' || key === '30d') {
    const days = key === '7d' ? 6 : 29;
    const start = new Date(today);
    start.setDate(today.getDate() - days);
    return {
      dateFrom: formatDateInput(start),
      dateTo: formatDateInput(today),
    };
  }
  if (key === 'month') {
    const start = new Date(today.getFullYear(), today.getMonth(), 1);
    return {
      dateFrom: formatDateInput(start),
      dateTo: formatDateInput(today),
    };
  }
  return { dateFrom: '', dateTo: '' };
}

const FIELD_GUIDE = [
  {
    name: 'Timestamp',
    description:
      'When the terminal recorded the event. CSV includes both local time and UTC; PDF uses the server timezone and prints it in the header.',
  },
  {
    name: 'Status / access result',
    description:
      'MEMBER = authorized member granted access. VISITOR = pre-enrolled visitor granted access. UNKNOWN = no registered match and access denied. ENROLLED = system enrollment event, never a door entry.',
  },
  {
    name: 'Person, username, role, contact',
    description:
      'Snapshot of the person linked to the fingerprint at the time of the event, including phone and email for members/visitors. Unknown events show “Unknown person”.',
  },
  {
    name: 'Device and slot',
    description:
      'Terminal name, device ID and the AS608 hardware slot (1–127) that matched or was enrolled. Enrollments also show the occupied slot.',
  },
  {
    name: 'Source',
    description:
      'Live report = received in real time. Buffered sync = replayed from device memory after a network interruption.',
  },
  {
    name: 'Notification',
    description:
      'CSV includes whether the owner email alert was sent for that event (PDF shows the event details and flags enrollment events separately).',
  },
];

function filenameFromResponse(response, fallback) {
  const disposition = response.headers?.['content-disposition'] || '';
  const match = /filename="?([^";]+)"?/i.exec(disposition);
  return match ? match[1] : fallback;
}

function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function describeExportError(error) {
  const data = error?.response?.data;
  if (data instanceof Blob) {
    try {
      const parsed = JSON.parse(await data.text());
      return (
        parsed?.detail ||
        parsed?.filetype?.[0] ||
        parsed?.errors?.filetype?.[0] ||
        'Could not generate the report.'
      );
    } catch {
      return 'Could not generate the report.';
    }
  }
  return getErrorMessage(error, 'Could not generate the report.');
}

function buildQueryParams(filters) {
  const params = {};
  if (filters.status) params.status = filters.status;
  if (filters.dateFrom) params.date_from = filters.dateFrom;
  if (filters.dateTo) params.date_to = filters.dateTo;
  if (filters.device) params.device = filters.device;
  if (filters.search) params.search = filters.search;
  return params;
}

function ReportStat({ label, value, hint, icon: Icon, tone }) {
  return (
    <div className={`report-stat report-stat-${tone}`}>
      <span className="report-stat-icon">
        <Icon size={18} />
      </span>
      <div>
        <span className="report-stat-label">{label}</span>
        <strong>{value}</strong>
        <small>{hint}</small>
      </div>
    </div>
  );
}

export function ReportsPage() {
  const toast = useToast();
  const { user } = useAuth();
  const isAdmin = Boolean(user?.is_staff || user?.is_superuser);
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [searchInput, setSearchInput] = useState('');
  const [devices, setDevices] = useState([]);
  const [summary, setSummary] = useState(null);
  const [preview, setPreview] = useState([]);
  const [loading, setLoading] = useState(true);
  const [exporting, setExporting] = useState('');
  const [error, setError] = useState('');
  const requestIdRef = useRef(0);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setFilters((current) => {
        const nextSearch = searchInput.trim();
        return current.search === nextSearch ? current : { ...current, search: nextSearch };
      });
    }, 350);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    let active = true;
    devicesApi
      .list({ page_size: 100 })
      .then(({ data }) => {
        if (active) setDevices(data.results || data);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, []);

  const loadReport = useCallback(async () => {
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    setLoading(true);
    setError('');
    try {
      const params = buildQueryParams(filters);
      const [summaryResponse, previewResponse] = await Promise.all([
        logsApi.reportSummary(params),
        logsApi.list({ ...params, page_size: 10 }),
      ]);
      if (requestId !== requestIdRef.current) return;
      setSummary(summaryResponse.data);
      setPreview(previewResponse.data.results || []);
    } catch (loadError) {
      if (requestId !== requestIdRef.current) return;
      setError(getErrorMessage(loadError, 'Could not load report data.'));
    } finally {
      if (requestId === requestIdRef.current) setLoading(false);
    }
  }, [filters]);

  useEffect(() => {
    loadReport();
  }, [loadReport]);

  const updateFilter = (name, value) => {
    setFilters((current) => ({ ...current, [name]: value }));
  };

  const resetFilters = () => {
    setFilters(EMPTY_FILTERS);
    setSearchInput('');
  };

  const applyDatePreset = (key) => {
    setFilters((current) => ({ ...current, ...presetRange(key) }));
  };

  const clearFilter = (name) => {
    if (name === 'search') setSearchInput('');
    updateFilter(name, '');
  };

  const hasFilters = Boolean(buildQueryParams(filters) && Object.keys(buildQueryParams(filters)).length);

  const handleExport = async (filetype) => {
    setExporting(filetype);
    setError('');
    try {
      const params = { filetype, ...buildQueryParams(filters) };
      const response = await logsApi.export(params);
      const fallback = `activity-report.${filetype}`;
      saveBlob(response.data, filenameFromResponse(response, fallback));
      toast.success(`${filetype.toUpperCase()} report downloaded.`);
    } catch (exportError) {
      const message = await describeExportError(exportError);
      setError(message);
      toast.error(message);
    } finally {
      setExporting('');
    }
  };

  const byStatus = Object.fromEntries(
    (summary?.by_status || []).map((row) => [row.status, row.count]),
  );
  const total = summary?.total ?? 0;
  const slots = summary?.slots;
  const statusRows = (summary?.by_status || []).map((row) => {
    const meta = STATUS_META[row.status] || {
      label: row.label || row.status,
      color: '#94a3b8',
      description: '',
    };
    return {
      ...row,
      meta,
      percent: total ? Math.round((row.count / total) * 100) : 0,
    };
  });
  const deviceRows = summary?.devices || [];
  const maxDeviceCount = Math.max(1, ...deviceRows.map((row) => row.count || 0));
  const source = summary?.source || { live: 0, buffered_sync: 0 };
  const sourceTotal = Math.max(1, (source.live || 0) + (source.buffered_sync || 0));
  const livePercent = Math.round(((source.live || 0) / sourceTotal) * 100);
  const bufferedPercent = Math.max(0, 100 - livePercent);

  const activeChips = [];
  if (filters.dateFrom || filters.dateTo) {
    activeChips.push({
      key: 'dates',
      label: `Dates: ${filters.dateFrom || 'start'} → ${filters.dateTo || 'today'}`,
      onRemove: () => {
        updateFilter('dateFrom', '');
        updateFilter('dateTo', '');
      },
    });
  }
  if (filters.status) {
    const option = STATUS_OPTIONS.find((item) => item.value === filters.status);
    activeChips.push({
      key: 'status',
      label: `Activity: ${option?.label || filters.status}`,
      onRemove: () => clearFilter('status'),
    });
  }
  if (filters.device) {
    const device = devices.find((item) => String(item.id) === String(filters.device));
    activeChips.push({
      key: 'device',
      label: `Device: ${device ? `${device.location_name} (${device.device_id})` : filters.device}`,
      onRemove: () => clearFilter('device'),
    });
  }
  if (filters.search) {
    activeChips.push({
      key: 'search',
      label: `Search: “${filters.search}”`,
      onRemove: () => clearFilter('search'),
    });
  }

  return (
    <div className="page reports-page">
      <PageHeader
        eyebrow="Reports & analytics"
        title="Professional activity reports"
        subtitle="Explore, understand, print and export every access event, identity type, device and fingerprint slot with full context."
        actions={
          <div className="head-actions">
            <button
              type="button"
              className="btn btn-ghost"
              onClick={loadReport}
              disabled={loading}
            >
              <RefreshCw size={15} className={loading ? 'spin' : ''} /> Refresh
            </button>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={resetFilters}
              disabled={!hasFilters}
            >
              <RotateCcw size={15} /> Reset filters
            </button>
          </div>
        }
      />

      <ErrorBanner message={error} onRetry={loadReport} />

      <section className="rep-header-card card">
        <div className="rep-header-main">
          <div className="card-title-row">
            <span className="card-icon card-icon-indigo">
              <FileText size={18} />
            </span>
            <div>
              <h2 className="card-title">Report workspace</h2>
              <p className="card-subtitle">
                {hasFilters
                  ? 'Showing a filtered slice of recorded activity.'
                  : 'Showing all recorded access and enrollment activity.'}
              </p>
            </div>
          </div>
          <div className="rep-meta-grid">
            <div>
              <span>Generated</span>
              <strong>{summary?.generated_at ? formatDateTime(summary.generated_at) : '—'}</strong>
            </div>
            <div>
              <span>Timezone</span>
              <strong>{summary?.timezone || 'Server timezone'}</strong>
            </div>
            <div>
              <span>First matching event</span>
              <strong>
                {summary?.range?.first_event ? formatDateTime(summary.range.first_event) : '—'}
              </strong>
            </div>
            <div>
              <span>Latest matching event</span>
              <strong>
                {summary?.range?.last_event ? formatDateTime(summary.range.last_event) : '—'}
              </strong>
            </div>
          </div>
        </div>
        <div className="rep-slots-badge">
          <Fingerprint size={22} />
          <div>
            <span>Fingerprint slots taken</span>
            <strong>
              {slots ? `${slots.occupied} / ${slots.total}` : '—'}
            </strong>
            <small>
              {slots ? `${slots.available} free · ${slots.reserved} reserved` : 'Slot register'}
            </small>
          </div>
        </div>
      </section>

      <section className="card filter-card report-filter-card">
        <div className="filter-row">
          <div className="card-title-row">
            <span className="card-icon card-icon-indigo">
              <CalendarRange size={17} />
            </span>
            <h2 className="card-title">Report filters</h2>
          </div>
          <div className="filter-count">
            {total} matching event{total === 1 ? '' : 's'}
          </div>
        </div>

        <div className="filter-grid report-filter-grid">
          <label className="field field-compact">
            <span className="field-label">From date</span>
            <input
              type="date"
              className="input"
              value={filters.dateFrom}
              max={filters.dateTo || undefined}
              onChange={(event) => updateFilter('dateFrom', event.target.value)}
            />
          </label>
          <label className="field field-compact">
            <span className="field-label">To date</span>
            <input
              type="date"
              className="input"
              value={filters.dateTo}
              min={filters.dateFrom || undefined}
              onChange={(event) => updateFilter('dateTo', event.target.value)}
            />
          </label>
          <label className="field field-compact">
            <span className="field-label">Activity type</span>
            <select
              className="select"
              value={filters.status}
              onChange={(event) => updateFilter('status', event.target.value)}
            >
              {STATUS_OPTIONS.map((option) => (
                <option key={option.value || 'all'} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field field-compact">
            <span className="field-label">Device</span>
            <select
              className="select"
              value={filters.device}
              onChange={(event) => updateFilter('device', event.target.value)}
            >
              <option value="">All devices</option>
              {devices.map((device) => (
                <option key={device.id} value={device.id}>
                  {device.location_name} · {device.device_id}
                </option>
              ))}
            </select>
          </label>
          <div className="field field-compact report-search-field">
            <span className="field-label">Search</span>
            <div className="search-wrap">
              <Search size={15} />
              <input
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="Name, username or location…"
                aria-label="Search report"
              />
            </div>
          </div>
        </div>

        <div className="report-preset-row">
          <span className="report-preset-label">
            <CalendarDays size={14} /> Quick range
          </span>
          <div className="report-presets" role="group" aria-label="Quick date ranges">
            {DATE_PRESETS.map((preset) => {
              const range = presetRange(preset.key);
              const active =
                filters.dateFrom === range.dateFrom && filters.dateTo === range.dateTo;
              return (
                <button
                  key={preset.key}
                  type="button"
                  className={`report-preset ${active ? 'is-active' : ''}`}
                  onClick={() => applyDatePreset(preset.key)}
                >
                  {preset.label}
                </button>
              );
            })}
          </div>
        </div>

        {activeChips.length ? (
          <div className="report-active-filters">
            <span className="report-active-label">Active filters</span>
            {activeChips.map((chip) => (
              <button
                key={chip.key}
                type="button"
                className="report-filter-chip"
                onClick={chip.onRemove}
                title="Remove filter"
              >
                {chip.label}
                <X size={12} />
              </button>
            ))}
            <button
              type="button"
              className="report-clear-link"
              onClick={resetFilters}
            >
              Clear all
            </button>
          </div>
        ) : null}
      </section>

      <div className="report-summary-grid">
        <ReportStat
          label="Total matching"
          value={loading && !summary ? '…' : total}
          hint="All activity rows"
          icon={Activity}
          tone="indigo"
        />
        <ReportStat
          label="Members granted"
          value={loading && !summary ? '…' : byStatus.MEMBER || 0}
          hint="Authorized entries"
          icon={UserCheck}
          tone="green"
        />
        <ReportStat
          label="Visitors granted"
          value={loading && !summary ? '…' : byStatus.VISITOR || 0}
          hint="Pre-enrolled guests"
          icon={Users}
          tone="blue"
        />
        <ReportStat
          label="Unknown / denied"
          value={loading && !summary ? '…' : byStatus.UNKNOWN || 0}
          hint="Intruder alerts"
          icon={ShieldAlert}
          tone="red"
        />
        <ReportStat
          label="Enrollments"
          value={loading && !summary ? '…' : byStatus.ENROLLED || 0}
          hint="Fingerprints stored"
          icon={Fingerprint}
          tone="amber"
        />
      </div>

      <div className="report-insights-grid">
        <section className="card report-insight-card">
          <header className="card-head">
            <div>
              <div className="card-title-row">
                <span className="card-icon card-icon-indigo">
                  <BarChart3 size={17} />
                </span>
                <h2 className="card-title">Activity mix</h2>
              </div>
              <p className="card-subtitle">
                How matching events split across members, visitors, unknowns and enrollments.
              </p>
            </div>
            <span className="report-insight-total">{total} total</span>
          </header>
          <div className="rep-status-bars">
            {statusRows.map((row) => (
              <div key={row.status} className="rep-status-row">
                <div className="rep-status-row-top">
                  <span className="rep-status-name">
                    <i style={{ background: row.meta.color }} />
                    <span>
                      <strong>{row.meta.label}</strong>
                      <small>{row.meta.description}</small>
                    </span>
                  </span>
                  <span className="rep-status-value">
                    <strong>{row.count}</strong>
                    <em>{row.percent}%</em>
                  </span>
                </div>
                <div className="rep-status-track">
                  <span
                    style={{
                      width: `${row.percent}%`,
                      background: row.meta.color,
                    }}
                  />
                </div>
              </div>
            ))}
          </div>
        </section>

        <section className="card report-insight-card">
          <header className="card-head">
            <div>
              <div className="card-title-row">
                <span className="card-icon card-icon-blue">
                  <Activity size={17} />
                </span>
                <h2 className="card-title">Devices & capture source</h2>
              </div>
              <p className="card-subtitle">
                Where matching events came from and how they reached the server.
              </p>
            </div>
          </header>

          <div className="rep-source-card">
            <div className="rep-source-head">
              <span>Live vs buffered sync</span>
              <strong>{sourceTotal} events</strong>
            </div>
            <div className="rep-source-track">
              <span
                className="rep-source-live"
                style={{ width: `${livePercent}%` }}
                title={`Live: ${source.live || 0}`}
              />
              <span
                className="rep-source-buffered"
                style={{ width: `${bufferedPercent}%` }}
                title={`Buffered: ${source.buffered_sync || 0}`}
              />
            </div>
            <div className="rep-source-legend">
              <span>
                <i className="dot-live" /> Live report <strong>{source.live || 0}</strong>
                <em>{livePercent}%</em>
              </span>
              <span>
                <i className="dot-buffered" /> Buffered sync{' '}
                <strong>{source.buffered_sync || 0}</strong>
                <em>{bufferedPercent}%</em>
              </span>
            </div>
          </div>

          {deviceRows.length ? (
            <ul className="rep-device-list">
              {deviceRows.map((row) => (
                <li key={`${row.device_id}-${row.location_name}`}>
                  <div className="rep-device-row-top">
                    <span>
                      <strong>{row.location_name}</strong>
                      <small>{row.device_id}</small>
                    </span>
                    <strong>{row.count}</strong>
                  </div>
                  <div className="rep-device-track">
                    <span
                      style={{
                        width: `${Math.round((row.count / maxDeviceCount) * 100)}%`,
                      }}
                    />
                  </div>
                </li>
              ))}
            </ul>
          ) : (
            <p className="rep-empty-note">No device activity matches these filters.</p>
          )}
        </section>
      </div>

      <div className="report-grid report-export-grid">
        <section className="card report-card report-card-pro">
          <span className="report-icon report-icon-csv">
            <FileSpreadsheet size={25} />
          </span>
          <div className="report-card-copy">
            <h2>CSV spreadsheet</h2>
            <p>
              Complete Excel-ready history with local + UTC timestamps, access result,
              person details, role, phone, email, device, slot, live/buffered source and
              notification status.
            </p>
            <ul className="report-feature-list">
              <li>All rows matching the current filters</li>
              <li>UTF-8 BOM for clean Excel opening</li>
              <li>Includes access-result descriptions and contact columns</li>
            </ul>
          </div>
          {isAdmin ? (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => handleExport('csv')}
              disabled={Boolean(exporting)}
            >
              <Download size={15} className={exporting === 'csv' ? 'spin' : ''} />
              {exporting === 'csv' ? 'Preparing CSV…' : 'Download CSV report'}
            </button>
          ) : (
            <p className="report-locked">
              <ShieldCheck size={14} /> Administrator access required
            </p>
          )}
        </section>

        <section className="card report-card report-card-pro">
          <span className="report-icon report-icon-pdf">
            <FileText size={25} />
          </span>
          <div className="report-card-copy">
            <h2>PDF report</h2>
            <p>
              Color-coded branded document with an indigo header, summary cards,
              activity mix, filter badges, detailed event table and page numbering.
              Capped at 3,000 rows — use CSV for complete history.
            </p>
            <ul className="report-feature-list">
              <li>Color-coded summary cards and status legend</li>
              <li>Detailed table with descriptions, contact and slot</li>
              <li>Branded footer and truncation notice when capped</li>
            </ul>
          </div>
          {isAdmin ? (
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => handleExport('pdf')}
              disabled={Boolean(exporting)}
            >
              <Download size={15} className={exporting === 'pdf' ? 'spin' : ''} />
              {exporting === 'pdf' ? 'Preparing PDF…' : 'Download PDF report'}
            </button>
          ) : (
            <p className="report-locked">
              <ShieldCheck size={14} /> Administrator access required
            </p>
          )}
        </section>
      </div>

      <section className="card table-card rep-preview-card">
        <header className="card-head">
          <div>
            <div className="card-title-row">
              <span className="card-icon card-icon-indigo">
                <Activity size={17} />
              </span>
              <h2 className="card-title">Live report preview</h2>
            </div>
            <p className="card-subtitle">
              Showing the latest {preview.length ? Math.min(preview.length, 10) : 0} of{' '}
              {total} matching events. The downloaded CSV/PDF uses the exact same filters.
            </p>
          </div>
          <div className="report-status-legend">
            {Object.entries(STATUS_META).map(([key, meta]) => (
              <span key={key}>
                <i style={{ background: meta.color }} />
                {meta.label}
              </span>
            ))}
          </div>
        </header>
        <div className="table-wrap">
          <table className="table report-preview-table">
            <thead>
              <tr>
                <th>Timestamp</th>
                <th>Status</th>
                <th>Person / description</th>
                <th>Device</th>
                <th>Role</th>
                <th>Slot</th>
                <th>Source</th>
                <th>Alert</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                Array.from({ length: 5 }).map((_, index) => (
                  <tr key={index}>
                    <td colSpan={8}>
                      <Skeleton className="table-skeleton" />
                    </td>
                  </tr>
                ))
              ) : preview.length ? (
                preview.map((log) => {
                  const isEnrolled = log.status === 'ENROLLED';
                  const displayName =
                    log.member?.full_name || log.member_name || 'Unknown person';
                  return (
                    <tr key={log.id}>
                      <td>
                        <div className="table-time">
                          <span>{formatDateTime(log.timestamp)}</span>
                          <small>{timeAgo(log.timestamp)}</small>
                        </div>
                      </td>
                      <td>
                        <StatusBadge status={log.status} />
                      </td>
                      <td>
                        <div className="report-preview-person">
                          <strong>
                            {isEnrolled
                              ? `Fingerprint enrolled in slot ${log.hardware_slot ?? '—'}`
                              : displayName}
                          </strong>
                          <span>
                            {isEnrolled
                              ? 'System enrollment event — not a door entry'
                              : log.member_username
                                ? `@${log.member_username}`
                                : log.status === 'UNKNOWN'
                                  ? 'No registered profile match — access denied'
                                  : 'Profile snapshot'}
                          </span>
                          {log.member?.phone_number || log.member?.email ? (
                            <small>
                              {[log.member?.phone_number, log.member?.email]
                                .filter(Boolean)
                                .join(' · ')}
                            </small>
                          ) : null}
                        </div>
                      </td>
                      <td>
                        <div className="table-device">
                          <span>{log.device?.location_name || '—'}</span>
                          <small>{log.device?.device_id || ''}</small>
                        </div>
                      </td>
                      <td>{STATUS_META[log.member_role]?.label || log.member_role || '—'}</td>
                      <td>{log.hardware_slot ?? '—'}</td>
                      <td>
                        <span
                          className={`source-pill ${
                            log.synced_from_device ? 'source-sync' : 'source-live'
                          }`}
                        >
                          {log.synced_from_device ? 'Buffered sync' : 'Live report'}
                        </span>
                      </td>
                      <td>
                        {log.notification_sent_at ? (
                          <span className="source-pill source-live">Alert sent</span>
                        ) : (
                          <span className="source-pill source-none">Not sent</span>
                        )}
                      </td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={8}>
                    <EmptyState
                      icon={Info}
                      title="No events match this report"
                      message="Adjust the dates, status, device or search filter and try again."
                    />
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <section className="card report-guide-card">
        <header className="card-head">
          <div>
            <div className="card-title-row">
              <span className="card-icon card-icon-blue">
                <Info size={17} />
              </span>
              <h2 className="card-title">What every report field means</h2>
            </div>
            <p className="card-subtitle">
              Full descriptions for dashboard readers, CSV columns and PDF report sections.
            </p>
          </div>
        </header>
        <div className="report-guide-grid">
          {FIELD_GUIDE.map((item) => (
            <div key={item.name} className="report-guide-item">
              <strong>{item.name}</strong>
              <p>{item.description}</p>
            </div>
          ))}
        </div>
        <div className="report-note report-note-inline">
          <ShieldCheck size={18} />
          <div>
            <strong>Reports respect the selected filters</strong>
            <p>
              Timestamps use the server timezone ({summary?.timezone || 'server timezone'}).
              Hardware enrollment events are system activity and are never treated as
              access grants. Only administrators can download CSV/PDF files; all signed-in
              accounts can preview and explore the report workspace.
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
