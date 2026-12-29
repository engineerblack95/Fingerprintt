import { useEffect } from 'react';
import {
  Check,
  Fingerprint,
  ShieldAlert,
  UserCheck,
  X,
} from 'lucide-react';

import { formatTime } from '../utils/format';

const POPUP_META = {
  MEMBER: {
    eyebrow: 'Success · Member entered',
    title: 'Access granted',
    windowLabel: 'Smart Entry · Access confirmation',
    tone: 'granted',
    icon: Check,
  },
  VISITOR: {
    eyebrow: 'Visitor access confirmed',
    title: 'Visitor entered',
    windowLabel: 'Smart Entry · Visitor confirmation',
    tone: 'visitor',
    icon: UserCheck,
  },
  UNKNOWN: {
    eyebrow: 'Security alert · Access denied',
    title: 'Intruder detected',
    windowLabel: 'Smart Entry · Security alert',
    tone: 'danger',
    icon: ShieldAlert,
  },
  ENROLLED: {
    eyebrow: 'Enrollment complete',
    title: 'Fingerprint enrolled',
    windowLabel: 'Smart Entry · Enrollment confirmation',
    tone: 'enrolled',
    icon: Fingerprint,
  },
};

export function alertFromEvent(event) {
  const status = POPUP_META[event.status] ? event.status : 'UNKNOWN';
  const meta = POPUP_META[status];
  const name =
    event.member?.full_name ||
    event.member_name ||
    (status === 'UNKNOWN' ? 'Unknown person' : status === 'ENROLLED' ? 'New fingerprint' : 'Unknown');
  return {
    id: event.id || `${status}-${Date.now()}`,
    status,
    meta,
    name,
    slot: event.hardware_slot ?? event.member?.hardware_slot ?? null,
    location: event.device?.location_name || 'Unknown device',
    timestamp: event.timestamp || new Date().toISOString(),
  };
}

export function AccessConfirmationPopup({ alert, onDismiss, duration = 9000 }) {
  useEffect(() => {
    if (!alert) return undefined;
    const timer = window.setTimeout(() => onDismiss(alert.id), duration);
    return () => window.clearTimeout(timer);
  }, [alert, duration, onDismiss]);

  if (!alert) return null;
  const { meta } = alert;
  const Icon = meta.icon;

  return (
    <section key={alert.id} className={`confirm-stage confirm-stage-${meta.tone}`}>
      <div
        className={`confirm-card confirm-${meta.tone}`}
        role="alert"
        aria-live="assertive"
      >
        <div className="confirm-window-bar">
          <span className="confirm-window-dots" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          <span className="confirm-window-label">{meta.windowLabel}</span>
          <button
            type="button"
            className="confirm-close"
            onClick={() => onDismiss(alert.id)}
            aria-label="Dismiss confirmation"
          >
            <X size={20} />
          </button>
        </div>

        <div className="confirm-card-body">
          <div className="confirm-medallion" aria-hidden="true">
            <span className="confirm-ring confirm-ring-one" />
            <span className="confirm-ring confirm-ring-two" />
            <span className="confirm-medallion-inner">
              <Icon size={102} strokeWidth={3} />
            </span>
          </div>

          <div className="confirm-copy">
            <div className="confirm-eyebrow">{meta.eyebrow}</div>
            <h2 className="confirm-title">{meta.title}</h2>
            <div className="confirm-name">{alert.name}</div>
            <div className="confirm-meta">
              {alert.slot && alert.status !== 'UNKNOWN' ? (
                <span className="confirm-slot">Sensor slot {alert.slot}</span>
              ) : null}
              <span>{alert.location}</span>
              <span>{formatTime(alert.timestamp)}</span>
            </div>
          </div>
        </div>

        <div className="confirm-progress" aria-hidden="true">
          <span style={{ animationDuration: `${duration}ms` }} />
        </div>
      </div>
    </section>
  );
}
