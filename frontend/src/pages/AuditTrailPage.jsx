import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ChevronDown,
  ChevronRight,
  Cpu,
  RefreshCw,
  RotateCcw,
  Search,
  ShieldCheck,
  User,
} from 'lucide-react';

import { auditApi, getErrorMessage } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { useAuditSocket } from '../hooks/useAuditSocket';
import { PAGE_SIZE } from '../utils/constants';
import { formatDateTime, timeAgo } from '../utils/format';
import { PageHeader } from '../components/PageHeader';
import { ErrorBanner } from '../components/ErrorBanner';
import { EmptyState } from '../components/EmptyState';
import { Skeleton } from '../components/Loader';
import { Pagination } from '../components/Pagination';

const EMPTY_FILTERS = {
  action: '',
  outcome: '',
  actor_type: '',
  target_type: '',
  source_channel: '',
  date_from: '',
  date_to: '',
  search: '',
};

const ACTION_OPTIONS = [
  'CREATE',
  'UPDATE',
  'DELETE',
  'LOGIN',
  'LOGIN_FAILED',
  'REGISTER',
  'PASSWORD_RESET',
  'GRANT',
  'DENY',
  'ENROLL_QUEUE',
  'ENROLL_START',
  'ENROLL_SUCCESS',
  'ENROLL_FAIL',
  'SLOT_TAKE',
  'SLOT_RELEASE',
  'SLOT_CONFLICT',
  'SLOT_DELETE_QUEUE',
  'SLOT_DELETE',
  'COMMAND_CLAIM',
  'COMMAND_RESULT',
  'SETTING_CHANGE',
];

const OUTCOME_OPTIONS = ['SUCCESS', 'FAILURE', 'DENIED', 'ERROR'];
const ACTOR_OPTIONS = [
  { value: 'USER', label: 'User' },
  { value: 'DEVICE', label: 'Device' },
  { value: 'SYSTEM', label: 'System' },
];
const TARGET_OPTIONS = [
  { value: 'MEMBER', label: 'Member' },
  { value: 'FINGERPRINT_SLOT', label: 'Fingerprint slot' },
  { value: 'DEVICE', label: 'Device' },
  { value: 'COMMAND', label: 'Device command' },
  { value: 'ENTRY_LOG', label: 'Entry log' },
  { value: 'USER', label: 'User account' },
  { value: 'SETTING', label: 'Setting' },
  { value: 'AUTH', label: 'Authentication' },
  { value: 'SYSTEM', label: 'System' },
];
const CHANNEL_OPTIONS = [
  { value: 'WEB_DASHBOARD', label: 'Web dashboard' },
  { value: 'DEVICE_API', label: 'Device API' },
  { value: 'DJANGO_ADMIN', label: 'Django admin' },
  { value: 'SYSTEM', label: 'System' },
  { value: 'API', label: 'API' },
];

function formatJson(value) {
  if (value === null || value === undefined) return '—';
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function AuditValuePanel({ log }) {
  return (
    <div className="audit-detail">
      <div className="audit-detail-grid">
        <div>
          <span>Reason / context</span>
          <p>{log.reason || 'No additional reason recorded.'}</p>
        </div>
        <div>
          <span>Source</span>
          <p>
            {log.source_channel_display || log.source_channel}
            {log.source_device_id ? ` · device ${log.source_device_id}` : ''}
            {log.source_ip ? ` · IP ${log.source_ip}` : ''}
          </p>
        </div>
        <div>
          <span>Target</span>
          <p>
            {log.target_type_display || log.target_type || '—'}
            {log.target_label || log.target_id
              ? ` · ${log.target_label || log.target_id}`
              : ''}
          </p>
        </div>
        <div>
          <span>Recorded at (UTC)</span>
          <p>{log.timestamp}</p>
        </div>
      </div>
      <div className="audit-values">
        <div>
          <span>Old value</span>
          <pre>{formatJson(log.old_value)}</pre>
        </div>
        <div>
          <span>New value</span>
          <pre>{formatJson(log.new_value)}</pre>
        </div>
      </div>
      {log.metadata ? (
        <div className="audit-values">
          <div>
            <span>Metadata</span>
            <pre>{formatJson(log.metadata)}</pre>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export function AuditTrailPage() {
  const { accessToken } = useAuth();
  const [logs, setLogs] = useState([]);
  const [count, setCount] = useState(0);
  const [page, setPage] = useState(1);
  const [filters, setFilters] = useState(EMPTY_FILTERS);
  const [searchInput, setSearchInput] = useState('');
  const [expandedId, setExpandedId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [refreshKey, setRefreshKey] = useState(0);
  const requestIdRef = useRef(0);
  const liveRefreshTimerRef = useRef(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      const nextSearch = searchInput.trim();
      setPage(1);
      setFilters((current) =>
        current.search === nextSearch ? current : { ...current, search: nextSearch },
      );
    }, 350);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const loadAudit = useCallback(async ({ silent = false } = {}) => {
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    if (!silent) setLoading(true);
    setError('');
    try {
      const params = { page, page_size: PAGE_SIZE };
      Object.entries(filters).forEach(([key, value]) => {
        if (value) params[key] = value;
      });
      const { data } = await auditApi.list(params);
      if (requestId !== requestIdRef.current) return;
      setLogs(data.results || []);
      setCount(data.count || 0);
    } catch (loadError) {
      if (requestId !== requestIdRef.current) return;
      setError(getErrorMessage(loadError, 'Could not load the audit trail.'));
    } finally {
      if (requestId === requestIdRef.current && !silent) setLoading(false);
    }
  }, [page, filters]);

  useEffect(() => {
    loadAudit();
  }, [loadAudit, refreshKey]);

  const scheduleLiveRefresh = useCallback(() => {
    window.clearTimeout(liveRefreshTimerRef.current);
    liveRefreshTimerRef.current = window.setTimeout(() => {
      loadAudit({ silent: true });
    }, 180);
  }, [loadAudit]);

  const { status: auditSocketStatus } = useAuditSocket({
    token: accessToken,
    onEvent: scheduleLiveRefresh,
    enabled: Boolean(accessToken),
  });

  // Fallback refresh in case the WebSocket is temporarily unavailable.
  useEffect(() => {
    const timer = window.setInterval(() => {
      loadAudit({ silent: true });
    }, 20000);
    return () => {
      window.clearInterval(timer);
      window.clearTimeout(liveRefreshTimerRef.current);
    };
  }, [loadAudit]);

  const liveLabel = {
    connected: 'Live',
    connecting: 'Connecting',
    reconnecting: 'Reconnecting',
    disconnected: 'Offline',
  }[auditSocketStatus];

  const updateFilter = (name, value) => {
    setFilters((current) => ({ ...current, [name]: value }));
    setPage(1);
  };

  const resetFilters = () => {
    setFilters(EMPTY_FILTERS);
    setSearchInput('');
    setPage(1);
  };

  const hasFilters = Object.values(filters).some(Boolean) || Boolean(searchInput);

  return (
    <div className="page audit-page">
      <PageHeader
        eyebrow="Security & compliance"
        title="Audit trail"
        subtitle="Immutable record of every login, access grant or denial, enrollment, slot change, device command and setting update — with actor, source, timestamp and old → new values."
        actions={
          <div className="head-actions">
            <span className="access-pill">
              <ShieldCheck size={14} /> Admin only
            </span>
            <span
              className={`live-pill live-${
                auditSocketStatus === 'connected'
                  ? 'connected'
                  : auditSocketStatus === 'disconnected'
                    ? 'disconnected'
                    : 'connecting'
              }`}
            >
              <span className="live-dot" /> {liveLabel}
            </span>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={() => setRefreshKey((current) => current + 1)}
              disabled={loading}
            >
              <RefreshCw size={15} className={loading ? 'spin' : ''} /> Refresh
            </button>
          </div>
        }
      />

      <ErrorBanner message={error} onRetry={() => loadAudit()} />

      <section className="card filter-card">
        <div className="filter-row">
          <div className="card-title-row">
            <span className="card-icon card-icon-indigo">
              <ShieldCheck size={17} />
            </span>
            <h2 className="card-title">Audit filters</h2>
          </div>
          <div className="filter-count">{count} audit records</div>
        </div>

        <div className="filter-grid audit-filter-grid">
          <label className="field field-compact">
            <span className="field-label">From date</span>
            <input
              type="date"
              className="input"
              value={filters.date_from}
              max={filters.date_to || undefined}
              onChange={(event) => updateFilter('date_from', event.target.value)}
            />
          </label>
          <label className="field field-compact">
            <span className="field-label">To date</span>
            <input
              type="date"
              className="input"
              value={filters.date_to}
              min={filters.date_from || undefined}
              onChange={(event) => updateFilter('date_to', event.target.value)}
            />
          </label>
          <label className="field field-compact">
            <span className="field-label">Action</span>
            <select
              className="select"
              value={filters.action}
              onChange={(event) => updateFilter('action', event.target.value)}
            >
              <option value="">All actions</option>
              {ACTION_OPTIONS.map((action) => (
                <option key={action} value={action}>
                  {action.replaceAll('_', ' ')}
                </option>
              ))}
            </select>
          </label>
          <label className="field field-compact">
            <span className="field-label">Outcome</span>
            <select
              className="select"
              value={filters.outcome}
              onChange={(event) => updateFilter('outcome', event.target.value)}
            >
              <option value="">All outcomes</option>
              {OUTCOME_OPTIONS.map((outcome) => (
                <option key={outcome} value={outcome}>
                  {outcome}
                </option>
              ))}
            </select>
          </label>
          <label className="field field-compact">
            <span className="field-label">Actor type</span>
            <select
              className="select"
              value={filters.actor_type}
              onChange={(event) => updateFilter('actor_type', event.target.value)}
            >
              <option value="">All actors</option>
              {ACTOR_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field field-compact">
            <span className="field-label">Target type</span>
            <select
              className="select"
              value={filters.target_type}
              onChange={(event) => updateFilter('target_type', event.target.value)}
            >
              <option value="">All targets</option>
              {TARGET_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="field field-compact">
            <span className="field-label">Source channel</span>
            <select
              className="select"
              value={filters.source_channel}
              onChange={(event) => updateFilter('source_channel', event.target.value)}
            >
              <option value="">All sources</option>
              {CHANNEL_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <div className="field field-compact audit-search-field">
            <span className="field-label">Search</span>
            <div className="search-wrap">
              <Search size={15} />
              <input
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder="Actor, target, reason, IP, device…"
                aria-label="Search audit trail"
              />
            </div>
          </div>
        </div>
        <div className="filter-reset audit-reset-row">
          <button
            type="button"
            className="btn btn-ghost btn-sm"
            onClick={resetFilters}
            disabled={!hasFilters}
          >
            <RotateCcw size={14} /> Reset filters
          </button>
        </div>
      </section>

      <section className="card table-card audit-table-card">
        <div className="table-wrap">
          <table className="table audit-table">
            <thead>
              <tr>
                <th aria-label="Expand" />
                <th>Timestamp</th>
                <th>Actor</th>
                <th>Action</th>
                <th>Target</th>
                <th>Outcome</th>
                <th>Source</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                Array.from({ length: 6 }).map((_, index) => (
                  <tr key={index}>
                    <td colSpan={8}>
                      <Skeleton className="table-skeleton" />
                    </td>
                  </tr>
                ))
              ) : logs.length ? (
                logs.map((log) => {
                  const expanded = expandedId === log.id;
                  return (
                    <FragmentRow
                      key={log.id}
                      log={log}
                      expanded={expanded}
                      onToggle={() => setExpandedId(expanded ? null : log.id)}
                    />
                  );
                })
              ) : (
                <tr>
                  <td colSpan={8}>
                    <EmptyState
                      icon={ShieldCheck}
                      title={hasFilters ? 'No audit records match' : 'No audit records yet'}
                      message={
                        hasFilters
                          ? 'Try widening the date range or clearing a filter.'
                          : 'Audit entries appear as soon as users, devices or admins act in the system.'
                      }
                    />
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      <Pagination
        page={page}
        count={count}
        pageSize={PAGE_SIZE}
        onPageChange={setPage}
        loading={loading}
      />
    </div>
  );
}

function FragmentRow({ log, expanded, onToggle }) {
  const ActorIcon =
    log.actor_type === 'DEVICE' ? Cpu : log.actor_type === 'USER' ? User : ShieldCheck;
  return (
    <>
      <tr className={`audit-row ${expanded ? 'audit-row-open' : ''}`} onClick={onToggle}>
        <td>
          <button
            type="button"
            className="btn-icon btn-icon-ghost audit-expand"
            onClick={(event) => {
              event.stopPropagation();
              onToggle();
            }}
            aria-label={expanded ? 'Collapse details' : 'Expand details'}
            aria-expanded={expanded}
          >
            {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          </button>
        </td>
        <td>
          <div className="table-time">
            <span>{formatDateTime(log.timestamp)}</span>
            <small>{timeAgo(log.timestamp)}</small>
          </div>
        </td>
        <td>
          <div className="audit-actor">
            <span className={`audit-actor-icon audit-actor-${log.actor_type.toLowerCase()}`}>
              <ActorIcon size={14} />
            </span>
            <div>
              <strong>{log.actor_label || log.actor_type_display}</strong>
              <small>{log.actor_type_display}</small>
            </div>
          </div>
        </td>
        <td>
          <span className={`audit-action audit-action-${log.action.toLowerCase()}`}>
            {log.action_display || log.action}
          </span>
        </td>
        <td>
          <div className="audit-target">
            <strong>
              {log.target_label || log.target_id || log.target_type_display || '—'}
            </strong>
            <small>{log.target_type_display || log.target_type || ''}</small>
          </div>
        </td>
        <td>
          <span className={`audit-outcome audit-outcome-${log.outcome.toLowerCase()}`}>
            {log.outcome_display || log.outcome}
          </span>
        </td>
        <td>
          <div className="audit-source">
            <span>{log.source_channel_display || log.source_channel}</span>
            <small>
              {[log.source_device_id, log.source_ip].filter(Boolean).join(' · ') || '—'}
            </small>
          </div>
        </td>
        <td className="audit-reason-cell">{log.reason || '—'}</td>
      </tr>
      {expanded ? (
        <tr className="audit-detail-row">
          <td colSpan={8}>
            <AuditValuePanel log={log} />
          </td>
        </tr>
      ) : null}
    </>
  );
}
