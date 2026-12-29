import { useCallback, useEffect, useRef, useState } from 'react';

import { buildSocketUrl } from './useDashboardSocket';

/**
 * Subscribes to the administrator-only audit WebSocket. Every new audit row is
 * pushed immediately so the Audit trail page updates in real time.
 */
export function useAuditSocket({ token, onEvent, enabled = true }) {
  const [status, setStatus] = useState('disconnected');
  const onEventRef = useRef(onEvent);
  const socketRef = useRef(null);
  const reconnectTimerRef = useRef(null);
  const pingTimerRef = useRef(null);
  const attemptsRef = useRef(0);
  const closedByUserRef = useRef(false);

  useEffect(() => {
    onEventRef.current = onEvent;
  }, [onEvent]);

  const connect = useCallback(() => {
    if (!token || !enabled) {
      setStatus('disconnected');
      return;
    }

    setStatus(attemptsRef.current > 0 ? 'reconnecting' : 'connecting');
    let socket;
    try {
      socket = new WebSocket(buildSocketUrl(token, '/ws/audit/'));
    } catch {
      setStatus('disconnected');
      return;
    }
    socketRef.current = socket;

    socket.onopen = () => {
      attemptsRef.current = 0;
      setStatus('connected');
      window.clearInterval(pingTimerRef.current);
      pingTimerRef.current = window.setInterval(() => {
        if (socket.readyState === WebSocket.OPEN) {
          socket.send(JSON.stringify({ type: 'ping' }));
        }
      }, 25000);
    };

    socket.onmessage = (messageEvent) => {
      try {
        const payload = JSON.parse(messageEvent.data);
        if (payload.type === 'audit_event') {
          onEventRef.current?.(payload);
        }
      } catch {
        // Ignore malformed frames.
      }
    };

    socket.onerror = () => {
      socket.close();
    };

    socket.onclose = () => {
      window.clearInterval(pingTimerRef.current);
      if (closedByUserRef.current) return;
      setStatus('disconnected');
      const delay = Math.min(1000 * 2 ** attemptsRef.current, 15000);
      attemptsRef.current += 1;
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = window.setTimeout(connect, delay);
    };
  }, [token, enabled]);

  useEffect(() => {
    closedByUserRef.current = false;
    connect();
    return () => {
      closedByUserRef.current = true;
      window.clearTimeout(reconnectTimerRef.current);
      window.clearInterval(pingTimerRef.current);
      if (socketRef.current) {
        socketRef.current.onclose = null;
        socketRef.current.close();
        socketRef.current = null;
      }
    };
  }, [connect]);

  return { status };
}
