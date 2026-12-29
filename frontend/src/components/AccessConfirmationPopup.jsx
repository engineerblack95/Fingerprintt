import { useEffect, useState } from 'react';
import {
  Check,
  Clock,
  Fingerprint,
  Mail,
  MapPin,
  Phone,
  ShieldAlert,
  UserX,
  X,
} from 'lucide-react';

import {
  formatDateTime,
  formatTime,
  initials,
  resolveMediaUrl,
} from '../utils/format';

const POPUP_META = {
  MEMBER: {
    eyebrow: 'Access confirmation',
    title: 'Access granted successfully',
    subtitle: 'Welcome home. The gate has been unlocked for this registered member.',
    tone: 'granted',
    badge: 'MEMBER',
    icon: Check,
  },
  VISITOR: {
    eyebrow: 'Visitor confirmation',
    title: 'Visitor entry confirmed',
    subtitle: 'A pre-enrolled visitor has been verified and allowed to enter.',
    tone: 'visitor',
    badge: 'VISITOR',
    icon: Check,
  },
  UNKNOWN: {
    eyebrow: 'Security alert',
    title: 'Intruder detected',
    subtitle: 'This fingerprint did not match any registered member or visitor. Access was denied.',
    tone: 'danger',
    badge: 'UNKNOWN',
    icon: X,
  },
  ENROLLED: {
    eyebrow: 'Enrollment confirmation',
    title: 'Fingerprint enrolled successfully',
    subtitle: 'The new fingerprint template was stored safely on the sensor.',
    tone: 'enrolled',
    badge: 'ENROLLED',
    icon: Fingerprint,
  },
};

export function alertFromEvent(event) {
  const status = POPUP_META[event.status] ? event.status : 'UNKNOWN';
  const meta = POPUP_META[status];
  const member = event.member || null;
  const name =
    member?.full_name ||
    event.member_name ||
    (status === 'UNKNOWN'
      ? 'Unknown person'
      : status === 'ENROLLED'
        ? 'New fingerprint'
        : 'Unknown');

  return {
    id: event.id || `${status}-${Date.now()}`,
    status,
    meta,
    name,
    username: member?.username || event.member_username || '',
    phone: member?.phone_number || '',
    email: member?.email || '',
    role: member?.role || event.member_role || status,
    photoUrl: resolveMediaUrl(member?.photo_url) || '',
    slot: event.hardware_slot ?? member?.hardware_slot ?? null,
    location: event.device?.location_name || 'Unknown device',
    timestamp: event.timestamp || new Date().toISOString(),
  };
}

export function AccessConfirmationPopup({ alert, onDismiss, duration = 10000 }) {
  const [imageFailed, setImageFailed] = useState(false);

  useEffect(() => {
    setImageFailed(false);
  }, [alert?.id]);

  useEffect(() => {
    if (!alert) return undefined;
    const timer = window.setTimeout(() => onDismiss(alert.id), duration);
    return () => window.clearTimeout(timer);
  }, [alert, duration, onDismiss]);

  if (!alert) return null;
  const { meta } = alert;
  const Icon = meta.icon;
  const isUnknown = alert.status === 'UNKNOWN';
  const isEnrolled = alert.status === 'ENROLLED';
  const showPhoto = alert.photoUrl && !imageFailed && !isUnknown && !isEnrolled;
  const roleLabel = isEnrolled
    ? 'Enrolled'
    : isUnknown
      ? 'Unknown'
      : alert.role === 'VISITOR'
        ? 'Visitor'
        : 'Member';

  return (
    <section key={alert.id} className={`confirm-stage confirm-stage-${meta.tone}`}>
      <article
        className={`confirm-card confirm-${meta.tone}`}
        role="alert"
        aria-live="assertive"
      >
        <button
          type="button"
          className="confirm-close"
          onClick={() => onDismiss(alert.id)}
          aria-label="Dismiss confirmation"
        >
          <X size={20} />
        </button>

        <header className="confirm-hero">
          <div className="confirm-circle-wrap" aria-hidden="true">
            <span className="confirm-halo confirm-halo-one" />
            <span className="confirm-halo confirm-halo-two" />
            <span className="confirm-circle">
              <Icon size={isEnrolled ? 78 : 92} strokeWidth={4.5} />
            </span>
          </div>
          <div className="confirm-eyebrow">{meta.eyebrow}</div>
          <h2 className="confirm-heading">{meta.title}</h2>
          <p className="confirm-subtitle">{meta.subtitle}</p>
        </header>

        <div className="confirm-profile">
          <div className="confirm-photo-area">
            {showPhoto ? (
              <img
                src={alert.photoUrl}
                alt={alert.name}
                onError={() => setImageFailed(true)}
              />
            ) : isUnknown ? (
              <div className="confirm-photo-fallback">
                <UserX size={78} strokeWidth={1.8} />
                <span>No registered profile match</span>
              </div>
            ) : isEnrolled ? (
              <div className="confirm-photo-fallback">
                <Fingerprint size={78} strokeWidth={1.8} />
                <span>Stored safely on sensor</span>
              </div>
            ) : (
              <div className="confirm-photo-fallback">
                <span className="confirm-initials">{initials(alert.name)}</span>
              </div>
            )}
            <span className="confirm-role-badge">
              <i aria-hidden="true" />
              {roleLabel}
            </span>
          </div>

          <div className="confirm-details">
            <div className="confirm-person-head">
              <strong>{alert.name}</strong>
              {alert.username ? <small>@{alert.username}</small> : null}
            </div>

            <div className="confirm-info-grid">
              {alert.phone ? (
                <span className="confirm-info-item">
                  <span className="confirm-info-icon"><Phone size={15} /></span>
                  <span>
                    <small>Phone</small>
                    {alert.phone}
                  </span>
                </span>
              ) : null}
              {alert.email ? (
                <span className="confirm-info-item">
                  <span className="confirm-info-icon"><Mail size={15} /></span>
                  <span>
                    <small>Email</small>
                    {alert.email}
                  </span>
                </span>
              ) : null}
              {isUnknown ? (
                <span className="confirm-info-item confirm-info-alert">
                  <span className="confirm-info-icon"><ShieldAlert size={15} /></span>
                  <span>
                    <small>Alert</small>
                    Unrecognised fingerprint
                  </span>
                </span>
              ) : null}
              {alert.slot ? (
                <span className="confirm-info-item">
                  <span className="confirm-info-icon"><Fingerprint size={15} /></span>
                  <span>
                    <small>Sensor slot</small>
                    Slot {alert.slot}
                  </span>
                </span>
              ) : null}
              <span className="confirm-info-item">
                <span className="confirm-info-icon"><MapPin size={15} /></span>
                <span>
                  <small>Device</small>
                  {alert.location}
                </span>
              </span>
              <span className="confirm-info-item">
                <span className="confirm-info-icon"><Clock size={15} /></span>
                <span>
                  <small>Detected at</small>
                  <time
                    dateTime={alert.timestamp}
                    title={formatDateTime(alert.timestamp)}
                  >
                    {formatTime(alert.timestamp)} · {formatDateTime(alert.timestamp)}
                  </time>
                </span>
              </span>
            </div>
          </div>
        </div>

        <div className="confirm-progress" aria-hidden="true">
          <span style={{ animationDuration: `${duration}ms` }} />
        </div>
      </article>
    </section>
  );
}
