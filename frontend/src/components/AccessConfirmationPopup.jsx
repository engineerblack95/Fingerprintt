import { useEffect } from 'react';
import {
  CheckCircle2,
  Fingerprint,
  ShieldAlert,
  UserCheck,
  X,
} from 'lucide-react';

import { formatTime } from '../utils/format';

const POPUP_META = {
  MEMBER: {
    eyebrow: 'ACCESS GRANTED',
    title: 'MEMBER ENTERED',
    tone: 'granted',
    icon: CheckCircle2,
  },
  VISITOR: {
    eyebrow: 'VISITOR ACCESS',
    title: 'VISITOR ENTERED',
    tone: 'visitor',
    icon: UserCheck,
  },
  UNKNOWN: {
    eyebrow: 'SECURITY ALERT',
    title: 'INTRUDER DETECTED',
    tone: 'danger',
    icon: ShieldAlert,
  },
  ENROLLED: {
    eyebrow: 'ENROLLMENT COMPLETE',
    title: 'FINGERPRINT ENROLLED',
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

export function AccessConfirmationPopup({ alert, onDismiss, duration = 6000 }) {
  useEffect(() => {
    if (!alert) return undefined;
    const timer = window.setTimeout(() => onDismiss(alert.id), duration);
    return () => window.clearTimeout(timer);
  }, [alert, duration, onDismiss]);

  if (!alert) return null;
  const { meta } = alert;
  const Icon = meta.icon;

  return (
    <div className="confirm-overlay" role="alert" aria-live="assertive">
      <div className={`confirm-popup confirm-${meta.tone}`}>
        <button
          type="button"
          className="confirm-close"
          onClick={() => onDismiss(alert.id)}
          aria-label="Dismiss confirmation"
        >
          <X size={20} />
        </button>
        <div className="confirm-icon-wrap">
          <span className="confirm-pulse" aria-hidden="true" />
          <Icon size={54} strokeWidth={2.6} />
        </div>
        <div className="confirm-eyebrow">{meta.eyebrow}</div>
        <div className="confirm-title">{meta.title}</div>
        <div className="confirm-name">{alert.name}</div>
        <div className="confirm-meta">
          {alert.status === 'ENROLLED' && alert.slot ? (
            <span className="confirm-slot">Sensor slot {alert.slot}</span>
          ) : null}
          <span>{alert.location}</span>
          <span>{formatTime(alert.timestamp)}</span>
        </div>
        <div className="confirm-progress" aria-hidden="true">
          <span style={{ animationDuration: `${duration}ms` }} />
        </div>
      </div>
    </div>
  );
}


