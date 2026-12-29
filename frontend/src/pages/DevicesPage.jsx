import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Fingerprint,
  RefreshCw,
  Router,
  ShieldCheck,
  Wifi,
  WifiOff,
} from 'lucide-react';

import { devicesApi, getErrorMessage, membersApi } from '../api/client';
import { useAuth } from '../context/AuthContext';
import { useToast } from '../context/ToastContext';
import { formatDateTime, timeAgo } from '../utils/format';
import { PageHeader } from '../components/PageHeader';
import { StatCard } from '../components/StatCard';
import { ErrorBanner } from '../components/ErrorBanner';
import { EmptyState } from '../components/EmptyState';
import { Skeleton, Spinner } from '../components/Loader';

const ACTIVE_ENROLLMENT_STATUSES = new Set(['PENDING', 'DELIVERED']);

function enrollmentMessage(command) {
  if (!command) return '';
  switch (command.status) {
    case 'PENDING':
      return 'Remote enrollment queued — waiting for the device to poll.';
    case 'DELIVERED':
      return 'Enrollment running — place the registered finger on the sensor twice.';
    case 'COMPLETED':
      return command.hardware_slot
        ? `Last remote enrollment completed in sensor slot ${command.hardware_slot}.`
        : 'Last remote enrollment completed.';
    case 'FAILED':
      return command.detail || 'Last remote enrollment failed. You can try again.';
    case 'EXPIRED':
      return 'Last remote enrollment expired before the device finished.';
    default:
      return command.detail || 'Remote enrollment status updated.';
  }
}

function DeviceCard({
  device,
  canManage,
  members,
  selectedMemberId,
  onMemberChange,
  targetSlot,
  onTargetSlotChange,
  slotRows,
  onEnroll,
  enrolling,
}) {
  const online = device.is_online;
  const enrollment = device.remote_enrollment;
  const enrollmentActive = ACTIVE_ENROLLMENT_STATUSES.has(enrollment?.status);
  const selectedMember = members.find(
    (member) => String(member.id) === String(selectedMemberId || ''),
  );
  const slotNumber = targetSlot === '' ? null : Number(targetSlot);
  const slotInfo = slotNumber
    ? slotRows.find((row) => row.slot_number === slotNumber)
    : null;
  const slotTaken =
    slotInfo &&
    slotInfo.status !== 'FREE' &&
    String(slotInfo.member_id || '') !== String(selectedMember?.id || '');
  const memberAlreadyEnrolled = Boolean(selectedMember?.hardware_slot);
  const enrollBlockedReason = memberAlreadyEnrolled
    ? `${selectedMember.full_name} already has a fingerprint in slot ${selectedMember.hardware_slot}.`
    : slotTaken
      ? `Slot ${slotNumber} is ${
          slotInfo.status === 'RESERVED'
            ? 'reserved for an active enrollment'
            : slotInfo.member_name
              ? `already taken by ${slotInfo.member_name}`
              : 'already occupied by an unassigned fingerprint'
        }.`
      : '';

  return (
    <article className={`device-card ${online ? 'device-online' : 'device-offline'}`}>
      <div className="device-card-top">
        <span className={`device-icon ${online ? 'online' : 'offline'}`}>
          <Router size={22} />
        </span>
        <span className={`device-state ${online ? 'state-online' : 'state-offline'}`}>
          <span className="live-dot" /> {online ? 'Online' : 'Offline'}
        </span>
      </div>
      <h3>{device.location_name}</h3>
      <span className="device-id">{device.device_id}</span>

      <div className="device-meta">
        <div>
          <span className="device-meta-label">Last seen</span>
          <strong>{device.last_seen_at ? timeAgo(device.last_seen_at) : 'Never'}</strong>
        </div>
        <div>
          <span className="device-meta-label">Exact time</span>
          <strong>{device.last_seen_at ? formatDateTime(device.last_seen_at) : '—'}</strong>
        </div>
      </div>

      {enrollment ? (
        <div
          className={`enrollment-status enrollment-${String(enrollment.status).toLowerCase()}`}
          role="status"
        >
          {enrollmentActive ? <Spinner size={14} /> : <Fingerprint size={14} />}
          <span>{enrollmentMessage(enrollment)}</span>
        </div>
      ) : null}

      {canManage ? (
        <div className="device-card-actions">
          <label className="enroll-assign-label">
            <span>Assign this fingerprint to</span>
            <select
              className="select enroll-person-select"
              value={selectedMemberId || ''}
              onChange={(event) => onMemberChange(event.target.value)}
              disabled={enrolling || enrollmentActive}
            >
              <option value="">Unassigned (button-only enrollment)</option>
              {members.map((member) => (
                <option key={member.id} value={member.id}>
                  {member.full_name} · {member.role === 'VISITOR' ? 'Visitor' : 'Member'}
                  {member.hardware_slot ? ` · slot ${member.hardware_slot}` : ''}
                </option>
              ))}
            </select>
          </label>
          <label className="enroll-assign-label">
            <span>Target sensor slot (optional)</span>
            <input
              type="number"
              min="1"
              max="127"
              className={`input ${slotTaken ? 'input-error' : ''}`}
              value={targetSlot}
              onChange={(event) => onTargetSlotChange(event.target.value)}
              placeholder="Auto — next free slot"
              disabled={enrolling || enrollmentActive}
            />
            {enrollBlockedReason ? (
              <span className="field-error">{enrollBlockedReason}</span>
            ) : (
              <span className="field-hint">
                Leave blank to use the next free AS608 slot, or choose a free slot 1–127.
              </span>
            )}
          </label>
          <button
            type="button"
            className="btn btn-primary enroll-btn-main"
            onClick={() => onEnroll(device)}
            disabled={enrolling || enrollmentActive || Boolean(enrollBlockedReason)}
            title={
              enrollBlockedReason ||
              (online
                ? 'Triggers the same fingerprint enrollment as the device button. Place the finger on the sensor twice.'
                : 'The device is offline; the command will run when it reconnects before it expires.')
            }
          >
            {enrolling ? <Spinner size={20} /> : <Fingerprint size={22} />}
            <span>
              <strong>
                {enrolling
                  ? 'Arming enrollment…'
                  : enrollmentActive
                    ? enrollment.status === 'DELIVERED'
                      ? 'Enrollment running'
                      : 'Command queued'
                    : 'ENROLL FINGERPRINT'}
              </strong>
              <small>
                {enrollmentActive
                  ? 'Waiting for the terminal'
                  : 'Place finger twice on the sensor'}
              </small>
            </span>
          </button>
        </div>
      ) : null}

      <div className="device-card-foot">
        {online ? <Wifi size={14} /> : <WifiOff size={14} />}
        {online ? 'Heartbeat received' : 'Waiting for heartbeat'}
      </div>
    </article>
  );
}

export function DevicesPage() {
  const { user } = useAuth();
  const toast = useToast();
  const isAdmin = Boolean(user?.is_staff || user?.is_superuser);
  const [devices, setDevices] = useState([]);
  const [members, setMembers] = useState([]);
  const [selectedMemberId, setSelectedMemberId] = useState('');
  const [targetSlot, setTargetSlot] = useState('');
  const [slotRows, setSlotRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [refreshKey, setRefreshKey] = useState(0);
  const [enrollingId, setEnrollingId] = useState(null);
  const requestIdRef = useRef(0);

  const loadDevices = useCallback(async ({ silent = false } = {}) => {
    const requestId = requestIdRef.current + 1;
    requestIdRef.current = requestId;
    if (!silent) {
      setLoading(true);
      setError('');
    }
    try {
      const { data } = await devicesApi.list({ page_size: 100 });
      if (requestId !== requestIdRef.current) return;
      setDevices(data.results || data);
      if (silent) setError('');
    } catch (loadError) {
      if (requestId !== requestIdRef.current) return;
      setError(getErrorMessage(loadError, 'Could not load devices.'));
    } finally {
      if (requestId === requestIdRef.current && !silent) setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadDevices();
  }, [loadDevices, refreshKey]);

  const refreshSlots = useCallback(async () => {
    try {
      const { data } = await membersApi.slots();
      setSlotRows(data.slots || []);
    } catch {
      // Keep the last known slot map; the server still enforces conflicts.
    }
  }, []);

  useEffect(() => {
    if (!isAdmin) return undefined;
    let cancelled = false;
    membersApi
      .list({ page_size: 100, is_active: 'true' })
      .then(({ data }) => {
        if (!cancelled) setMembers(data.results || data);
      })
      .catch(() => {
        if (!cancelled) setMembers([]);
      });
    membersApi
      .slots()
      .then(({ data }) => {
        if (!cancelled) setSlotRows(data.slots || []);
      })
      .catch(() => {
        if (!cancelled) setSlotRows([]);
      });
    return () => {
      cancelled = true;
    };
  }, [isAdmin, refreshKey]);

  const hasActiveEnrollment = devices.some((device) =>
    ACTIVE_ENROLLMENT_STATUSES.has(device.remote_enrollment?.status),
  );

  useEffect(() => {
    if (!hasActiveEnrollment) return undefined;
    const timer = window.setInterval(() => {
      loadDevices({ silent: true });
    }, 2500);
    return () => window.clearInterval(timer);
  }, [hasActiveEnrollment, loadDevices]);

  const handleEnroll = async (device) => {
    setEnrollingId(device.id);
    try {
      const payload = { member_id: selectedMemberId || null };
      if (targetSlot !== '') payload.slot_number = Number(targetSlot);
      const { data } = await devicesApi.enroll(device.id, payload);
      toast.success(data.detail || 'Remote enrollment command queued.');
      if (data.command) {
        setDevices((current) =>
          current.map((item) =>
            item.id === device.id ? { ...item, remote_enrollment: data.command } : item,
          ),
        );
      }
      loadDevices({ silent: true });
      refreshSlots();
    } catch (enrollError) {
      toast.error(getErrorMessage(enrollError, 'Could not queue remote enrollment.'));
      refreshSlots();
    } finally {
      setEnrollingId(null);
    }
  };

  const online = devices.filter((device) => device.is_online).length;
  const offline = devices.length - online;

  return (
    <div className="page">
      <PageHeader
        eyebrow="Hardware"
        title="Devices"
        subtitle="Fingerprint terminals reporting heartbeats and receiving remote enrollment commands."
        actions={
          <div className="head-actions">
            {!isAdmin ? (
              <span className="access-pill">
                <ShieldCheck size={14} /> View only
              </span>
            ) : null}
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

      <ErrorBanner message={error} onRetry={loadDevices} />

      <div className="stats-grid stats-grid-3">
        <StatCard
          label="Installed devices"
          value={devices.length}
          icon={Router}
          tone="indigo"
          hint="Registered terminals"
          loading={loading}
        />
        <StatCard
          label="Online now"
          value={online}
          icon={Wifi}
          tone="green"
          hint="Recent heartbeat received"
          loading={loading}
        />
        <StatCard
          label="Offline"
          value={offline}
          icon={WifiOff}
          tone="red"
          hint="No recent heartbeat"
          loading={loading}
        />
      </div>

      {loading ? (
        <div className="devices-grid">
          {Array.from({ length: 3 }).map((_, index) => (
            <Skeleton key={index} className="device-skeleton" />
          ))}
        </div>
      ) : devices.length ? (
        <div className="devices-grid">
          {devices.map((device) => (
            <DeviceCard
              key={device.id}
              device={device}
              canManage={isAdmin}
              members={members}
              selectedMemberId={selectedMemberId}
              onMemberChange={setSelectedMemberId}
              targetSlot={targetSlot}
              onTargetSlotChange={setTargetSlot}
              slotRows={slotRows}
              onEnroll={handleEnroll}
              enrolling={enrollingId === device.id}
            />
          ))}
        </div>
      ) : (
        <div className="card">
          <EmptyState
            icon={ShieldCheck}
            title="No devices registered"
            message="Register a fingerprint terminal with `python manage.py create_device` to start receiving events."
          />
        </div>
      )}

      <div className="info-strip">
        <ShieldCheck size={16} />
        <span>
          Devices authenticate with an API key and send only match results. Administrators can
          trigger the same two-step enrollment as the physical button from any device card above
          when the terminal's push button is unavailable.
        </span>
      </div>
    </div>
  );
}
