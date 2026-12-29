import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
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
              Printable branded document with title, generated time, timezone, applied
              filters, summary counters, status legend, detailed event table and page
              numbers. Capped at 3,000 rows — use CSV for complete history.
            </p>
            <ul className="report-feature-list">
              <li>Summary statistics and status definitions</li>
              <li>Detailed table with descriptions, contact and slot</li>
              <li>Page footer and truncation notice when capped</li>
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
              Latest 10 matching events. The downloaded CSV/PDF uses the exact same filters.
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
