import { useEffect, useState } from 'react';
import {
  AlertTriangle,
  Cpu,
  Fingerprint,
  Loader2,
  LockKeyhole,
  ShieldCheck,
  Trash2,
} from 'lucide-react';

import { devicesApi, getErrorMessage, membersApi } from '../api/client';
import { useToast } from '../context/ToastContext';
import { formatDateTime } from '../utils/format';
import { Modal } from './Modal';

const SOURCE_LABELS = {
  PHYSICAL_BUTTON: 'Physical button',
  REMOTE_DASHBOARD: 'Remote dashboard',
  MANUAL_ASSIGNMENT: 'Manual assignment',
  HISTORICAL_IMPORT: 'Historical import',
  API: 'Device API',
};

function statusHint(pendingDelete) {
  switch (pendingDelete.status) {
    case 'PENDING':
      return `Removed from the dashboard, database and member profile. Waiting for ${pendingDelete.deviceId || 'the device'} to erase sensor memory.`;
    case 'DELIVERED':
      return 'Removed from the system. The terminal is erasing the fingerprint from AS608 sensor memory…';
    case 'EXPIRED':
      return 'Removed from the system, but sensor cleanup expired before the device confirmed it. The remaining sensor template can no longer grant access.';
    case 'FAILED':
      return pendingDelete.detail
        ? `Removed from the system, but sensor cleanup failed: ${pendingDelete.detail}`
        : 'Removed from the system, but the device could not erase sensor memory. The remaining sensor template can no longer grant access.';
    default:
      return pendingDelete.detail || 'Processing…';
  }
}

export function SlotOccupancyCard({
  slots,
  loading = false,
  isAdmin = false,
  onChanged,
}) {
  const toast = useToast();
  const total = slots?.total ?? 127;
  const occupied = slots?.occupied ?? 0;
  const reserved = slots?.reserved ?? 0;
  const available = slots?.available ?? Math.max(0, total - occupied - reserved);
  const percent = slots?.percent_used ?? (total ? (occupied / total) * 100 : 0);
  const takenSlots = slots?.occupied_slots || slots?.recent || [];

  const [confirmSlot, setConfirmSlot] = useState(null);
  const [devices, setDevices] = useState([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState('');
  const [devicesLoading, setDevicesLoading] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const [pendingDelete, setPendingDelete] = useState(null);

  useEffect(() => {
    if (!confirmSlot || !isAdmin) return undefined;
    let active = true;
    setDevices([]);
    setDevicesLoading(true);
    devicesApi
      .list({ page_size: 100 })
      .then(({ data }) => {
        if (!active) return;
        const list = data.results || data || [];
        setDevices(list);
        if (confirmSlot.device_id) {
          setSelectedDeviceId(confirmSlot.device_id);
        } else if (list.length) {
          setSelectedDeviceId(list[0].device_id || String(list[0].id));
        }
      })
      .catch(() => {
        if (active) setDevices([]);
      })
      .finally(() => {
        if (active) setDevicesLoading(false);
      });
    return () => {
      active = false;
    };
  }, [confirmSlot, isAdmin]);

  useEffect(() => {
    if (!pendingDelete?.commandId) return undefined;
    let cancelled = false;
    let finished = false;
    const commandId = pendingDelete.commandId;

    const tick = async () => {
      if (finished || cancelled) return;
      try {
        const { data } = await membersApi.deleteCommand(commandId);
        if (cancelled) return;
        const command = data.command;
        const status = command.status;
        if (status === 'COMPLETED') {
          finished = true;
          toast.success(
            `Slot ${data.slot_number} was deleted from the system and erased from sensor memory.`,
          );
          setPendingDelete(null);
          onChanged?.();
          return;
        }
        if (status === 'FAILED' || status === 'EXPIRED') {
          finished = true;
          toast.error(
            `Slot ${data.slot_number} is already removed from the system, but sensor cleanup ${status.toLowerCase()}${command.detail ? `: ${command.detail}` : '.'}`,
          );
          setPendingDelete(null);
          onChanged?.();
          return;
        }
        setPendingDelete((current) =>
          current && current.commandId === commandId
            ? {
                ...current,
                status,
                detail: command.detail || current.detail,
              }
            : current,
        );
      } catch (pollError) {
        if (pollError?.response?.status === 404) {
          finished = true;
          setPendingDelete(null);
        }
      }
    };

    tick();
    const timer = window.setInterval(tick, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [pendingDelete?.commandId, onChanged, toast]);

  const openDeleteDialog = (slot) => {
    setConfirmSlot(slot);
    setSelectedDeviceId(slot.device_id || '');
    setDeleteError('');
  };

  const closeDeleteDialog = () => {
    if (deleting) return;
    setConfirmSlot(null);
    setDeleteError('');
  };

  const handleDelete = async () => {
    if (!confirmSlot) return;
    setDeleting(true);
    setDeleteError('');
    try {
      const payload = {};
      const deviceId = selectedDeviceId || confirmSlot.device_id;
      if (deviceId) payload.device_id = deviceId;
      const { data } = await membersApi.deleteSlot(confirmSlot.slot_number, payload);
      const command = data.command;
      const slotNumber = confirmSlot.slot_number;
      setConfirmSlot(null);
      setPendingDelete({
        commandId: command.id,
        status: command.status,
        detail: data.detail,
        slotNumber,
        deviceId: data.device_id,
        deviceOnline: data.device_online,
      });
      // The backend removes the slot from the dashboard/database immediately;
      // refresh stats right away while sensor cleanup finishes in the background.
      onChanged?.();
      toast.success(
        data.device_online
          ? `Slot ${slotNumber} deleted from the system. ${data.device_id} is erasing sensor memory now…`
          : `Slot ${slotNumber} deleted from the system. ${data.device_id} is offline; sensor memory will be erased when it reconnects (or cleanup expires).`,
      );
    } catch (deleteFailure) {
      const message = getErrorMessage(
        deleteFailure,
        'Could not delete slot.',
      );
      setDeleteError(message);
      toast.error(message);
    } finally {
      setDeleting(false);
    }
  };

  const pendingSlotBusy =
    pendingDelete &&
    ['PENDING', 'DELIVERED'].includes(pendingDelete.status);

  return (
    <section className="card slot-card">
      <div className="slot-card-glow" aria-hidden="true" />
      <header className="slot-card-head">
        <div className="card-title-row">
          <span className="card-icon card-icon-indigo">
            <Fingerprint size={18} />
          </span>
          <div>
            <h2 className="card-title">Fingerprint slots taken</h2>
            <p className="card-subtitle">
              Live AS608 sensor occupancy, stored permanently in the database.
            </p>
          </div>
        </div>
        <span className="slot-live-badge">
          <ShieldCheck size={13} /> Database synced
        </span>
      </header>

      <div className="slot-card-body">
        <div className="slot-hero">
          <div className="slot-number">
            {loading ? '—' : occupied}
            <span>/ {total}</span>
          </div>
          <div className="slot-hero-copy">
            <strong>slots already taken</strong>
            <span>{percent.toFixed(1)}% of sensor capacity used</span>
          </div>
        </div>

        <div className="slot-progress" aria-label={`${occupied} of ${total} slots occupied`}>
          <span className="slot-progress-fill" style={{ width: `${Math.min(100, percent)}%` }} />
        </div>

        <div className="slot-metrics">
          <div className="slot-metric slot-metric-taken">
            <LockKeyhole size={16} />
            <strong>{occupied}</strong>
            <span>Taken</span>
          </div>
          <div className="slot-metric slot-metric-free">
            <Cpu size={16} />
            <strong>{available}</strong>
            <span>Available</span>
          </div>
          <div className="slot-metric slot-metric-reserved">
            <Fingerprint size={16} />
            <strong>{reserved}</strong>
            <span>Reserved</span>
          </div>
        </div>

        {pendingDelete ? (
          <div
            className={`slot-delete-progress slot-delete-${String(
              pendingDelete.status || 'pending',
            ).toLowerCase()}`}
            role="status"
          >
            {pendingSlotBusy ? (
              <Loader2 size={17} className="spin" />
            ) : (
              <AlertTriangle size={17} />
            )}
            <div>
              <strong>
                Slot {pendingDelete.slotNumber} deleted
                {pendingSlotBusy ? ' — erasing sensor memory…' : ' — sensor cleanup incomplete'}
              </strong>
              <span>{statusHint(pendingDelete)}</span>
            </div>
          </div>
        ) : null}

        <div className="slot-recent">
          <div className="slot-recent-head">
            <span className="slot-recent-title">
              Taken slots ({takenSlots.length})
            </span>
            {isAdmin ? (
              <span className="slot-recent-hint">
                Administrators can erase any taken slot from sensor memory and the database.
              </span>
            ) : (
              <span className="slot-recent-hint">
                Read-only view — sign in as an administrator to delete slots.
              </span>
            )}
          </div>
          {takenSlots.length ? (
            <ul className="slot-list">
              {takenSlots.map((row) => (
                <li key={row.slot_number} className="slot-list-row">
                  <span className="slot-chip">Slot {row.slot_number}</span>
                  <div className="slot-row-copy">
                    <strong>{row.member_name || 'Unassigned'}</strong>
                    <small>
                      {[
                        row.device_id || SOURCE_LABELS[row.source] || 'Sensor memory',
                        row.enrolled_at ? formatDateTime(row.enrolled_at) : '',
                      ]
                        .filter(Boolean)
                        .join(' · ')}
                    </small>
                  </div>
                  {isAdmin ? (
                    <button
                      type="button"
                      className="slot-delete-btn"
                      onClick={() => openDeleteDialog(row)}
                      disabled={Boolean(pendingSlotBusy) || deleting}
                      title={`Delete slot ${row.slot_number} from sensor memory and database`}
                    >
                      <Trash2 size={14} />
                      Delete
                    </button>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : (
            <p className="slot-empty">No fingerprints enrolled yet. Waiting for the first enrollment.</p>
          )}
        </div>
      </div>

      <Modal
        open={Boolean(confirmSlot)}
        title={`Delete fingerprint slot ${confirmSlot?.slot_number ?? ''}?`}
        subtitle="This also removes the fingerprint from the physical AS608 sensor."
        onClose={closeDeleteDialog}
        size="sm"
        footer={
          <>
            <button
              type="button"
              className="btn btn-ghost"
              onClick={closeDeleteDialog}
              disabled={deleting}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn btn-danger"
              onClick={handleDelete}
              disabled={deleting}
            >
              {deleting ? (
                <Loader2 size={16} className="spin" />
              ) : (
                <Trash2 size={16} />
              )}
              {deleting ? 'Deleting slot…' : 'Delete slot everywhere'}
            </button>
          </>
        }
      >
        {confirmSlot ? (
          <div className="slot-delete-dialog">
            <p className="slot-delete-warning">
              <AlertTriangle size={17} />
              This permanently erases the fingerprint template from sensor memory,
              deletes it from the database, and clears the slot from the linked person&apos;s
              profile. They will need to enroll again to use the sensor.
            </p>
            <dl className="slot-delete-facts">
              <div>
                <dt>Slot</dt>
                <dd>{confirmSlot.slot_number}</dd>
              </div>
              <div>
                <dt>Owner</dt>
                <dd>{confirmSlot.member_name || 'Unassigned / orphaned slot'}</dd>
              </div>
              <div>
                <dt>Source</dt>
                <dd>{SOURCE_LABELS[confirmSlot.source] || confirmSlot.source || 'Sensor memory'}</dd>
              </div>
              <div>
                <dt>Enrolled</dt>
                <dd>
                  {confirmSlot.enrolled_at
                    ? formatDateTime(confirmSlot.enrolled_at)
                    : 'Unknown'}
                </dd>
              </div>
            </dl>
            {!confirmSlot.device_id && isAdmin ? (
              <label className="field field-compact">
                <span className="field-label">Terminal holding this slot</span>
                {devicesLoading ? (
                  <div className="slot-device-loading">
                    <Loader2 size={14} className="spin" /> Loading devices…
                  </div>
                ) : devices.length > 1 ? (
                  <select
                    className="select"
                    value={selectedDeviceId}
                    onChange={(event) => setSelectedDeviceId(event.target.value)}
                    disabled={deleting}
                  >
                    {devices.map((device) => (
                      <option key={device.id} value={device.device_id}>
                        {device.location_name} · {device.device_id}
                        {device.is_online ? ' · online' : ' · offline'}
                      </option>
                    ))}
                  </select>
                ) : devices.length === 1 ? (
                  <div className="slot-device-fixed">
                    {devices[0].location_name} · {devices[0].device_id}
                  </div>
                ) : (
                  <div className="slot-device-fixed slot-device-none">
                    No fingerprint device is registered.
                  </div>
                )}
              </label>
            ) : null}
            {deleteError ? (
              <p className="slot-delete-error" role="alert">
                <AlertTriangle size={15} /> {deleteError}
              </p>
            ) : null}
          </div>
        ) : null}
      </Modal>
    </section>
  );
}
