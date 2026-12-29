import { Cpu, Fingerprint, LockKeyhole, ShieldCheck } from 'lucide-react';

import { formatDateTime } from '../utils/format';

export function SlotOccupancyCard({ slots, loading = false }) {
  const total = slots?.total ?? 127;
  const occupied = slots?.occupied ?? 0;
  const reserved = slots?.reserved ?? 0;
  const available = slots?.available ?? Math.max(0, total - occupied - reserved);
  const percent = slots?.percent_used ?? (total ? (occupied / total) * 100 : 0);
  const recent = slots?.recent || [];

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

        <div className="slot-recent">
          <span className="slot-recent-title">Recently occupied slots</span>
          {recent.length ? (
            <ul>
              {recent.map((row) => (
                <li key={row.slot_number}>
                  <span className="slot-chip">Slot {row.slot_number}</span>
                  <span className="slot-owner">{row.member_name || 'Unassigned'}</span>
                  <span className="slot-time">
                    {row.enrolled_at ? formatDateTime(row.enrolled_at) : ''}
                  </span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="slot-empty">No fingerprints enrolled yet. Waiting for the first enrollment.</p>
          )}
        </div>
      </div>
    </section>
  );
}
