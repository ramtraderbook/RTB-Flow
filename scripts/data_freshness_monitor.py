"""Optional read-only Data monitor; no application imports or process control."""
import argparse
from collections import deque
from datetime import datetime, timezone
import http.client
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import urllib.parse
import urllib.request


MAX_JSON_BYTES = 262145
MAX_SESSION_SNAPSHOT_BYTES = 16_777_216
MAX_STATE_BYTES = 65536
MAX_BACKEND_LOG_TAIL_BYTES = 8192
MAX_LOG_FILE_BYTES = 1_048_576
DEFAULT_SUPERVISOR_STALE_SECONDS = 180.0
SESSION_HEARTBEAT_STALE_SECONDS = 45.0
DEFAULT_ENTRY_HOLD_ALERT_SECONDS = 60.0

_REDACT_PATTERNS = (
    (re.compile(r"(input_value\s*=\s*)(?:'[^']*'|\"[^\"]*\"|\S+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"([a-z][a-z0-9+.-]*://[^\s'\",)]+)", re.IGNORECASE), "[REDACTED_URL]"),
    (re.compile(r"((?:proxy-)?authorization\s*[:=]\s*)(?:(?:bearer|basic|token)\s+)?(?:'[^']*'|\"[^\"]*\"|[^\s'\",)]+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"((?:token|secret|api[_-]?key|password)\s*[:=]\s*)(?:'[^']*'|\"[^\"]*\"|\S+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"\b[0-9]{6,}:[A-Za-z0-9_-]{16,}\b"), "[REDACTED]"),
    (re.compile(r"\b[A-Za-z0-9_-]{32,}\b"), "[REDACTED]"),
)


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _format_utc_hhmm(raw_iso):
    if not isinstance(raw_iso, str) or not raw_iso.strip():
        return ''
    try:
        parsed = datetime.fromisoformat(raw_iso)
    except ValueError:
        return ''
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime('%H:%M UTC')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def classify(hot, recorder, expect_recorder, hf_recorder=None, expect_hf_recorder=False):
    if not isinstance(hot, dict):
        return 'health_unreachable'
    age = hot.get('aggtrade_age_ms')
    if isinstance(age, bool) or not isinstance(age, (int, float)) or not math.isfinite(age) or age < 0:
        return 'trade_unknown'
    if age > 15000:
        return 'trade_stale'
    ws = hot.get('websocket')
    if not isinstance(ws, dict) or not isinstance(ws.get('connected'), bool):
        return 'ws_unknown'
    if not ws['connected']:
        return 'ws_disconnected'
    if hot.get('healthy') is not True:
        return 'health_degraded'
    if expect_recorder:
        if not isinstance(recorder, dict) or not isinstance(recorder.get('running'), bool):
            return 'recorder_unknown'
        if not recorder['running']:
            return 'recorder_stopped'
    if expect_hf_recorder:
        if not isinstance(hf_recorder, dict) or not isinstance(hf_recorder.get('running'), bool):
            return 'hf_recorder_unknown'
        if not hf_recorder['running']:
            return 'hf_recorder_stopped'
    return 'ok'


def classify_node(health, now_ms=None, stale_seconds=15):
    """Validate the loopback indicator node without assuming missing data is healthy."""
    if not isinstance(health, dict):
        return 'indicator_node_unreachable'
    if health.get('status') != 'ok':
        return 'indicator_node_unhealthy'
    tape = health.get('tape')
    if not isinstance(tape, dict) or tape.get('stale') is not False:
        return 'indicator_node_tape_stale'
    timestamp = health.get('last_trade_ts_ms')
    now = int(time.time() * 1000) if now_ms is None else now_ms
    if not _is_int(timestamp) or timestamp <= 0 or not 0 <= now - timestamp <= stale_seconds * 1000:
        return 'indicator_node_trade_stale'
    feeds = health.get('feeds')
    if not isinstance(feeds, dict) or any(not isinstance(feeds.get(name), dict) or feeds[name].get('running') is not True for name in ('funding', 'net_positions', 'liquidation')):
        return 'indicator_node_feed_stopped'
    return 'ok'


def sanitize_diagnostic(text, max_len=160):
    if not isinstance(text, str):
        return ''
    cleaned = ' '.join(text.split())
    for pattern, replacement in _REDACT_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len - 3].rstrip() + '...'
    return cleaned


def format_duration(seconds):
    total_s = max(0, int(round(seconds)))
    hours, rem = divmod(total_s, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f'{hours}h {minutes}m' if minutes else f'{hours}h'
    if minutes > 0:
        return f'{minutes}m'
    return f'{secs}s'


def read_supervisor_state(logs_dir):
    if not logs_dir:
        return None
    path = Path(logs_dir) / 'supervisor_state.json'
    try:
        with open(path, 'rb') as handle:
            raw = handle.read(MAX_STATE_BYTES + 1)
        if len(raw) > MAX_STATE_BYTES:
            return None
        data = json.loads(raw.decode('utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeError, ValueError):
        return None


def check_supervisor(state, now_utc=None, stale_seconds=DEFAULT_SUPERVISOR_STALE_SECONDS):
    if not isinstance(state, dict):
        return 'supervisor_unknown'
    if state.get('supervisor_intentionally_stopped') is True:
        return 'supervisor_stopped'
    raw_hb = state.get('supervisor_heartbeat_at')
    if not isinstance(raw_hb, str) or not raw_hb:
        return 'supervisor_stale'
    try:
        hb = datetime.fromisoformat(raw_hb)
    except ValueError:
        return 'supervisor_stale'
    if hb.tzinfo is None:
        hb = hb.replace(tzinfo=timezone.utc)
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if (now - hb).total_seconds() > stale_seconds:
        return 'supervisor_stale'
    return 'ok'


def read_last_backend_error(logs_dir):
    if not logs_dir:
        return ''
    path = Path(logs_dir) / 'backend.log'
    try:
        with open(path, 'rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - MAX_BACKEND_LOG_TAIL_BYTES))
            chunk = handle.read(MAX_BACKEND_LOG_TAIL_BYTES)
        lines = [line.strip() for line in chunk.decode('utf-8', errors='replace').splitlines() if line.strip()]
    except OSError:
        return ''
    for line in reversed(lines):
        if any(marker in line for marker in ('Error:', 'Exception:', 'CRITICAL', 'ERROR', 'ValidationError')):
            if line.startswith('Traceback '):
                continue
            return sanitize_diagnostic(line)
    return ''


def build_diagnostic_context(logs_dir, now_utc=None, stale_seconds=DEFAULT_SUPERVISOR_STALE_SECONDS):
    if not logs_dir:
        return ''
    parts = []
    state = read_supervisor_state(logs_dir)
    if isinstance(state, dict):
        sup_parts = []
        sup_status = check_supervisor(state, now_utc=now_utc, stale_seconds=stale_seconds)
        if sup_status != 'ok':
            sup_parts.append(sup_status)
        if state.get('in_cooldown') is True:
            cd_details = []
            cd_count = state.get('cooldown_count')
            if _is_int(cd_count):
                cd_details.append(str(cd_count))
            until_utc = _format_utc_hhmm(state.get('cooldown_until'))
            if until_utc:
                cd_details.append(f'hasta {until_utc}')
            if cd_details:
                sup_parts.append(f"cooldown activo ({', '.join(cd_details)})")
            else:
                sup_parts.append('cooldown activo')
        restarts = state.get('session_restart_count')
        if _is_int(restarts):
            sup_parts.append(f'reinicios={restarts}')
        if sup_parts:
            parts.append('sup: ' + ', '.join(sup_parts))
    err = read_last_backend_error(logs_dir)
    if err:
        parts.append('err: ' + err)
    return ' | '.join(parts)


class RecorderProgress:
    def __init__(self, counter_field='current_session_diffs', stalled_code='recorder_stalled', unknown_code='recorder_unknown'):
        self.counter_field = counter_field
        self.stalled_code = stalled_code
        self.unknown_code = unknown_code
        self.previous = None

    def observe(self, recorder):
        counter = recorder.get(self.counter_field) if isinstance(recorder, dict) else None
        session = recorder.get('recording_since') if isinstance(recorder, dict) else None
        try:
            if not isinstance(session, str) or not session:
                raise ValueError
            datetime.fromisoformat(session)
        except ValueError:
            self.previous = None
            return self.unknown_code
        if isinstance(counter, bool) or not isinstance(counter, int) or counter < 0:
            self.previous = None
            return self.unknown_code
        previous = self.previous
        self.previous = (session, counter)
        if previous is None or previous[0] != session or counter < previous[1]:
            return 'recorder_baseline'
        if counter == previous[1]:
            return self.stalled_code
        return 'ok'


class Incidents:
    def __init__(self, threshold, sender, repeat_intervals=(), clock=time.monotonic, context_fn=None, on_delivery=None):
        self.threshold = threshold
        self.sender = sender
        self.repeat_intervals = tuple(repeat_intervals)
        self.clock = clock
        self.context_fn = context_fn
        self.on_delivery = on_delivery
        self.count = 0
        self.incident = None
        self.incident_started_at = None
        self.next_repeat_at = None
        self.repeat_index = 0
        self.queue = deque()

    def enqueue(self, message):
        if len(self.queue) >= 128:
            print('Monitor notification queue full; notification dropped', file=sys.stderr)
            return
        self.queue.append(message)

    def _with_context(self, message):
        if self.context_fn is None:
            return message
        ctx = self.context_fn()
        return f'{message} | {ctx}' if ctx else message

    def observe(self, result):
        if result == 'recorder_baseline':
            result = self.incident if self.incident in ('recorder_stalled', 'hf_recorder_stalled') else 'ok'
        now = self.clock()
        if result == 'ok':
            if self.incident is not None:
                if self.repeat_intervals and self.incident_started_at is not None:
                    elapsed = format_duration(now - self.incident_started_at)
                    self.enqueue(f'RECOVERY ({elapsed}): {self.incident}')
                else:
                    self.enqueue('RECOVERY: ' + self.incident)
            self.count = 0
            self.incident = None
            self.incident_started_at = None
            self.next_repeat_at = None
            self.repeat_index = 0
        else:
            self.count += 1
            if self.count >= self.threshold and self.incident is None:
                self.incident = result
                self.incident_started_at = now
                self.repeat_index = 0
                if self.repeat_intervals:
                    self.next_repeat_at = now + self.repeat_intervals[0]
                self.enqueue(self._with_context('ALERT: ' + result))
            elif self.incident is not None and self.next_repeat_at is not None and now >= self.next_repeat_at:
                elapsed = format_duration(now - self.incident_started_at)
                self.enqueue(self._with_context(f'ALERT (persistente {elapsed}): {result}'))
                self.repeat_index = min(self.repeat_index + 1, len(self.repeat_intervals) - 1)
                self.next_repeat_at = now + self.repeat_intervals[self.repeat_index]
        self.flush_one()

    def flush_one(self):
        if not self.queue:
            return
        message = self.queue[0]
        ok = bool(self.sender(message))
        if ok:
            self.queue.popleft()
        if self.on_delivery is not None:
            self.on_delivery(message, ok)


class DailyHeartbeat:
    def __init__(self, hours, now_fn=datetime.now):
        self.hours = frozenset(hours)
        self.now_fn = now_fn
        self.last_slot = None

    def due(self):
        if not self.hours:
            return None
        now = self.now_fn()
        slot = (now.date(), now.hour)
        if now.hour in self.hours and slot != self.last_slot:
            self.last_slot = slot
            return now
        return None


# ── Trading-session safety alerts (S6) ───────────────────────────────────────
#
# Watches the snapshots under logs/sessions/*/snapshot.json. One message per
# episode and one on recovery; old sessions that ended cleanly (status
# "offline") never alert.

_SESSION_CONDITIONS = (
    "dead_with_position",
    "unconfirmed_flat",
    "protection_fault",
    "unproved_difference",
    "kill_switch",
    "entry_hold",
)

_SESSION_CONDITION_LABELS = {
    "dead_with_position": "muerte con posible posición abierta",
    "unconfirmed_flat": "terminó sin confirmar plano",
    "protection_fault": "falla de protección",
    "unproved_difference": "diferencia sin probar con el venue",
    "kill_switch": "kill switch activado",
    "entry_hold": "retención de entradas por demora de datos",
}


def _session_int_or_none(value):
    return value if _is_int(value) else None


def _session_snapshot_has_open_exposure(snapshot):
    position = snapshot.get('position')
    if isinstance(position, dict):
        if position:
            return True
    elif position not in (None, False, 0):
        return True
    for key in ('open_orders', 'live_orders', 'open_algo_orders'):
        value = snapshot.get(key)
        if isinstance(value, list) and value:
            return True
    return False


def _session_has_incomplete_result(snapshot):
    reason = snapshot.get('result_incomplete_reason')
    return isinstance(reason, str) and bool(reason.strip())


def _session_flatten_symbol(snapshot):
    raw = str(snapshot.get('symbol') or 'BTCUSDT').strip().upper()
    for suffix in ('-PERP', '_PERP', '.BINANCE', '-BINANCE'):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)]
    if '-' in raw:
        raw = raw.split('-', 1)[0]
    if '.' in raw:
        raw = raw.split('.', 1)[0]
    return raw or 'BTCUSDT'


def _session_flatten_command(snapshot):
    venue = snapshot.get('execution_venue')
    if venue not in ('binance_testnet', 'binance_mainnet'):
        return None
    venv = (
        '.venv-nautilus/Scripts/python.exe' if os.name == 'nt'
        else '.venv-nautilus/bin/python'
    )
    symbol = _session_flatten_symbol(snapshot)
    parts = [venv, 'scripts/flatten_venue.py']
    if venue == 'binance_mainnet':
        parts += ['--mainnet', '--flatten', '--confirm', f'FLATTEN-MAINNET-{symbol}']
    else:
        parts += ['--flatten', '--confirm', f'FLATTEN-{symbol}']
    return ' '.join(parts)


def _session_snapshot_is_fresh(snapshot, path, now_s, stale_seconds):
    hb = snapshot.get('heartbeat_ts')
    if hb is not None:
        try:
            hb_s = float(hb) / 1000.0
        except (TypeError, ValueError):
            hb_s = None
        if hb_s is not None and math.isfinite(hb_s):
            return (now_s - hb_s) < stale_seconds
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return False
    return (now_s - mtime) < stale_seconds


def read_session_snapshots(sessions_dir):
    """Return list of (session_id, path, snapshot) for readable snapshots."""
    if not sessions_dir:
        return []
    root = Path(sessions_dir)
    if not root.is_dir():
        return []
    out = []
    for path in sorted(root.glob('*/snapshot.json')):
        try:
            with open(path, 'rb') as handle:
                raw = handle.read(MAX_SESSION_SNAPSHOT_BYTES + 1)
            if len(raw) > MAX_SESSION_SNAPSHOT_BYTES:
                continue
            data = json.loads(raw.decode('utf-8'))
        except (OSError, UnicodeError, ValueError):
            continue
        if isinstance(data, dict):
            out.append((path.parent.name, path, data))
    return out


class SessionAlerts:
    """Per-session, per-condition episode tracker (one alert + one recovery)."""

    def __init__(
        self,
        *,
        entry_hold_seconds=DEFAULT_ENTRY_HOLD_ALERT_SECONDS,
        stale_seconds=SESSION_HEARTBEAT_STALE_SECONDS,
    ):
        self.entry_hold_seconds = float(entry_hold_seconds)
        self.stale_seconds = float(stale_seconds)
        self._active = {}
        self._entry_hold_since = {}

    def _conditions(self, sid, path, snapshot, now_s):
        inactive = {code: (False, None) for code in _SESSION_CONDITIONS}
        status = snapshot.get('status')
        if status == 'reconciliation_refused':
            self._entry_hold_since.pop(sid, None)
            return inactive
        if status == 'offline':
            self._entry_hold_since.pop(sid, None)
            possible = _session_snapshot_has_open_exposure(snapshot)
            incomplete = _session_has_incomplete_result(snapshot)
            unconfirmed = possible or incomplete
            return {
                **inactive,
                'unconfirmed_flat': (
                    unconfirmed,
                    _session_flatten_command(snapshot) if possible else None,
                ),
            }

        fresh = _session_snapshot_is_fresh(snapshot, path, now_s, self.stale_seconds)
        dead = not fresh
        possible = _session_snapshot_has_open_exposure(snapshot)
        dead_with_position = dead and possible

        protection_fault_count = _session_int_or_none(snapshot.get('protection_fault_count'))
        if protection_fault_count is None and isinstance(snapshot.get('protection_faults'), dict):
            protection_fault_count = _session_int_or_none(
                snapshot['protection_faults'].get('count')
            )
        protection_fault = protection_fault_count is not None and protection_fault_count > 0

        mass_status = snapshot.get('mass_status_reconciliation')
        unproved = (
            _session_int_or_none(mass_status.get('unproved_in_a_row'))
            if isinstance(mass_status, dict) else None
        )
        unproved_difference = unproved is not None and unproved > 0

        gate = snapshot.get('gate_status')
        kill_switch = (
            isinstance(gate, dict) and gate.get('kill_switch_tripped') is True
        )

        delay = snapshot.get('data_delay')
        hold_now = isinstance(delay, dict) and delay.get('entry_hold') is True
        if hold_now:
            since = self._entry_hold_since.setdefault(sid, now_s)
            entry_hold = (now_s - since) >= self.entry_hold_seconds
        else:
            self._entry_hold_since.pop(sid, None)
            entry_hold = False

        return {
            'dead_with_position': (
                dead_with_position,
                _session_flatten_command(snapshot) if dead_with_position else None,
            ),
            'unconfirmed_flat': (False, None),
            'protection_fault': (protection_fault, protection_fault_count),
            'unproved_difference': (unproved_difference, unproved),
            'kill_switch': (kill_switch, None),
            'entry_hold': (
                entry_hold,
                f'{self.entry_hold_seconds:g}' if entry_hold else None,
            ),
        }

    @staticmethod
    def _alert_message(sid, code, detail):
        if code == 'dead_with_position':
            if detail:
                return (
                    f'ALERTA SESIÓN {sid}: muerte con posible posición abierta — '
                    f'aplanar con: {detail}'
                )
            return (
                f'ALERTA SESIÓN {sid}: muerte con posible posición abierta '
                '(sin comando de flatten: ejecución simulada)'
            )
        if code == 'unconfirmed_flat':
            if detail:
                return (
                    f'ALERTA SESIÓN {sid}: terminó sin confirmar plano — '
                    f'aplanar con: {detail}'
                )
            return (
                f'ALERTA SESIÓN {sid}: terminó sin confirmar plano — '
                'verificar el venue en modo solo lectura'
            )
        if code == 'protection_fault':
            return f'ALERTA SESIÓN {sid}: falla de protección (count={detail})'
        if code == 'unproved_difference':
            return (
                f'ALERTA SESIÓN {sid}: diferencia sin probar con el venue '
                f'(unproved_in_a_row={detail})'
            )
        if code == 'kill_switch':
            return f'ALERTA SESIÓN {sid}: kill switch activado'
        return (
            f'ALERTA SESIÓN {sid}: retención de entradas por demora de datos '
            f'(>{detail}s)'
        )

    def observe(self, sessions_dir, now_s):
        messages = []
        snapshots = read_session_snapshots(sessions_dir)
        current_ids = set()
        for sid, path, snapshot in snapshots:
            current_ids.add(sid)
            conditions = self._conditions(sid, path, snapshot, now_s)
            for code in _SESSION_CONDITIONS:
                active, detail = conditions[code]
                key = (sid, code)
                was_active = self._active.get(key, False)
                if active and not was_active:
                    self._active[key] = True
                    messages.append(self._alert_message(sid, code, detail))
                elif not active and was_active:
                    self._active.pop(key, None)
                    messages.append(
                        f'RECUPERACIÓN SESIÓN {sid}: {_SESSION_CONDITION_LABELS[code]}'
                    )
        unreadable_ids = set()
        if sessions_dir:
            root = Path(sessions_dir)
            if root.is_dir():
                for path in root.glob('*/snapshot.json'):
                    sid = path.parent.name
                    if sid not in current_ids and path.exists():
                        unreadable_ids.add(sid)
        for key in list(self._active):
            sid, code = key
            if sid not in current_ids and sid not in unreadable_ids:
                self._active.pop(key, None)
                messages.append(
                    f'RECUPERACIÓN SESIÓN {sid}: {_SESSION_CONDITION_LABELS[code]}'
                )
        for sid in list(self._entry_hold_since):
            if sid not in current_ids and sid not in unreadable_ids:
                self._entry_hold_since.pop(sid, None)
        return messages


def append_event_log(log_file, status, message):
    if not log_file:
        return
    path = Path(log_file)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= MAX_LOG_FILE_BYTES:
            rotated = path.with_name(path.name + '.1')
            path.replace(rotated)
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        line = f'{stamp} | {status} | {sanitize_diagnostic(message, max_len=400)}\n'
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(line)
    except OSError:
        pass


def parse_repeat_intervals(raw):
    if not raw or not raw.strip():
        return ()
    intervals = []
    for part in raw.split(','):
        part = part.strip()
        if not part:
            continue
        intervals.append(positive(part))
    return tuple(intervals)


def parse_heartbeat_hours(raw):
    if not raw or not raw.strip():
        return ()
    hours = []
    for part in raw.split(','):
        part = part.strip()
        if not part:
            continue
        try:
            hour = int(part)
        except ValueError as exc:
            raise argparse.ArgumentTypeError('heartbeat hours must be integers 0..23') from exc
        if hour < 0 or hour > 23:
            raise argparse.ArgumentTypeError('heartbeat hours must be integers 0..23')
        hours.append(hour)
    return tuple(sorted(set(hours)))


def read_json(url, timeout):
    try:
        with OPENER.open(url, timeout=timeout) as response:
            return json.loads(response.read(MAX_JSON_BYTES))
    except (OSError, ValueError, http.client.HTTPException):
        return None


def telegram(token, chat, message, timeout):
    data = urllib.parse.urlencode({'chat_id': chat, 'text': message}).encode()
    request = urllib.request.Request('https://api.telegram.org/bot' + token + '/sendMessage', data=data, method='POST')
    try:
        with OPENER.open(request, timeout=timeout) as response:
            return json.loads(response.read(MAX_JSON_BYTES)).get('ok') is True
    except (OSError, ValueError, AttributeError, http.client.HTTPException):
        return False


def positive(value):
    try:
        result = float(value)
        if math.isfinite(result) and result > 0:
            return result
    except ValueError:
        pass
    raise argparse.ArgumentTypeError('must be finite and positive')


def monitor_credentials(path):
    keys = ('RTB_MONITOR_TELEGRAM_TOKEN', 'RTB_MONITOR_TELEGRAM_CHAT_ID')
    values = {}
    # Avoid opening the file when both process values are already provided.
    if not all(key in os.environ for key in keys):
        try:
            with open(path, encoding='utf-8') as source:
                for line in source:
                    line = line.strip()
                    if not line or line.startswith('#'):
                        continue
                    if line.startswith('export '):
                        line = line[7:].lstrip()
                    key, separator, value = line.partition('=')
                    key, value = key.strip(), value.strip()
                    if separator and key in keys:
                        if len(value) >= 2 and value[0] in ('"', "'") and value[-1] == value[0]:
                            value = value[1:-1]
                        values[key] = value
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError):
            values.clear()
            print('Nota: no se pudo leer el archivo de credenciales; se ignorará.', file=sys.stderr)
    return tuple(os.environ.get(key, values.get(key, '')) for key in keys)


def _format_heartbeat(now_local, state_obj, hf_recorder, l2_recorder, logs_dir, stale_seconds, current_result='ok'):
    hhmm = now_local.strftime('%H:%M')
    if state_obj.incident is not None:
        elapsed = ''
        if state_obj.incident_started_at is not None:
            elapsed = f', {format_duration(state_obj.clock() - state_obj.incident_started_at)}'
        ctx = build_diagnostic_context(logs_dir, stale_seconds=stale_seconds)
        suffix = f' | {ctx}' if ctx else ''
        return f'⚠️ RTB-Flow heartbeat ({hhmm}): INCIDENTE ACTIVO ({state_obj.incident}{elapsed}){suffix}'
    if current_result != 'ok' or state_obj.count > 0:
        reason = current_result if current_result != 'ok' else 'degraded'
        ctx = build_diagnostic_context(logs_dir, stale_seconds=stale_seconds)
        suffix = f' | {ctx}' if ctx else ''
        return f'⚠️ RTB-Flow heartbeat ({hhmm}): fallo transitorio ({reason}, {state_obj.count}/{state_obj.threshold}){suffix}'
    details = ['Data OK']
    if isinstance(hf_recorder, dict) and _is_int(hf_recorder.get('current_session_snapshots')):
        details.append(f"HF: {hf_recorder['current_session_snapshots']} snaps")
    if isinstance(l2_recorder, dict) and _is_int(l2_recorder.get('current_session_diffs')):
        details.append(f"L2: {l2_recorder['current_session_diffs']} diffs")
    sup_state = read_supervisor_state(logs_dir) if logs_dir else None
    if isinstance(sup_state, dict) and _is_int(sup_state.get('session_restart_count')):
        details.append(f"reinicios: {sup_state['session_restart_count']}")
    return f'✅ RTB-Flow heartbeat ({hhmm}): ' + ' | '.join(details)


def main():
    parser = argparse.ArgumentParser(description='Read-only Data health monitor; credentials from environment or env file.')
    parser.add_argument('--base-url', default='http://127.0.0.1:8000', help='Loopback Data API origin')
    parser.add_argument('--interval', type=positive, default=30, help='Seconds between polls (default 30)')
    parser.add_argument('--timeout', type=positive, default=5, help='HTTP timeout seconds (default 5)')
    parser.add_argument('--failures', type=int, default=3, help='Consecutive failed polls before alert (default 3)')
    node_check = parser.add_mutually_exclusive_group()
    node_check.add_argument('--expect-indicator-node', dest='expect_indicator_node', action='store_true', help='Check indicator node on loopback port 8002')
    node_check.add_argument('--no-expect-indicator-node', dest='expect_indicator_node', action='store_false', help='Disable node check for legacy rollback')
    parser.set_defaults(expect_indicator_node=os.environ.get('RTB_MONITOR_INDICATOR_NODE', '1') != '0')
    parser.add_argument('--indicator-node-stale-seconds', type=positive, default=15, help='Maximum node trade age in seconds (default 15)')
    parser.add_argument('--expect-l2-recorder', action='store_true', help='Alert if L2 raw recorder is stopped, unknown, or not progressing')
    parser.add_argument('--expect-hf-recorder', action='store_true', help='Alert if HF depth recorder is stopped, unknown, or not progressing')
    parser.add_argument('--logs-dir', default='', help='Optional read-only logs directory for supervisor state and backend error context')
    parser.add_argument('--supervisor-stale-seconds', type=positive, default=DEFAULT_SUPERVISOR_STALE_SECONDS,
                        help='Max supervisor heartbeat age in seconds when --logs-dir is set (default 180)')
    parser.add_argument('--sessions-dir', default='',
                        help='Read-only directory with trading session snapshots (default: <logs-dir>/sessions when --logs-dir is set; empty disables session alerts)')
    parser.add_argument('--session-stale-seconds', type=positive, default=SESSION_HEARTBEAT_STALE_SECONDS,
                        help='Max session heartbeat age in seconds before the session counts as stopped (default 45)')
    parser.add_argument('--entry-hold-seconds', type=positive, default=DEFAULT_ENTRY_HOLD_ALERT_SECONDS,
                        help='Seconds of continuous entry hold before alerting (default 60)')
    parser.add_argument('--repeat-intervals', type=parse_repeat_intervals, default=(),
                        help='Comma-separated escalation repeat intervals in seconds while an incident persists (e.g. 900,3600,7200)')
    parser.add_argument('--heartbeat-hours', type=parse_heartbeat_hours, default=(),
                        help='Comma-separated local hours (0-23) for periodic health heartbeat messages (e.g. 8,20)')
    parser.add_argument('--log-file', default='', help='Optional file path to append timestamped alert/delivery events')
    parser.add_argument('--send-test', action='store_true', help='Send one Telegram test message and exit')
    localappdata = os.environ.get('LOCALAPPDATA')
    credential_dir = Path(localappdata) / 'RTB-Flow' if localappdata else Path.home() / '.rtb-flow'
    parser.add_argument('--env-file', default=str(credential_dir / 'telegram_monitor.ini'),
                        help='Credential file (default: LOCALAPPDATA/RTB-Flow/telegram_monitor.ini or ~/.rtb-flow/telegram_monitor.ini); process environment takes precedence')
    args = parser.parse_args()
    try:
        origin = urllib.parse.urlsplit(args.base_url)
        port = origin.port
        valid = (origin.scheme == 'http' and origin.hostname in ('127.0.0.1', 'localhost', '::1')
                 and not origin.username and not origin.password and origin.path in ('', '/')
                 and not origin.query and not origin.fragment and (port is None or port > 0))
    except ValueError:
        valid = False
    if not valid or args.failures < 1:
        parser.error('base URL must be a loopback HTTP origin and failures must be positive')
    token, chat = monitor_credentials(args.env_file)
    if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token) or not re.fullmatch(r'-?[0-9]+', chat):
        parser.error('Agregue RTB_MONITOR_TELEGRAM_TOKEN y RTB_MONITOR_TELEGRAM_CHAT_ID al archivo telegram_monitor.ini con un editor, o configúrelos en el entorno del proceso.')
    base = args.base_url.rstrip('/')
    if args.send_test:
        hot = read_json(base + '/api/health/hot-path', args.timeout)
        recorder = read_json(base + '/api/recorder/depth-l2-raw/status', args.timeout) if args.expect_l2_recorder else None
        hf_recorder = read_json(base + '/api/recorder/depth-hf/status', args.timeout) if args.expect_hf_recorder else None
        result = classify(hot, recorder, args.expect_l2_recorder, hf_recorder=hf_recorder, expect_hf_recorder=args.expect_hf_recorder)
        if result == 'ok' and args.logs_dir:
            sup_status = check_supervisor(read_supervisor_state(args.logs_dir), stale_seconds=args.supervisor_stale_seconds)
            if sup_status != 'ok':
                result = sup_status
        if result == 'ok' and args.expect_indicator_node:
            result = classify_node(read_json('http://127.0.0.1:8002/health', args.timeout), stale_seconds=args.indicator_node_stale_seconds)
        status = 'sana' if result == 'ok' else result
        message = f'✅ RTB-Flow monitor: prueba de alerta. Data: {status}'
        if telegram(token, chat, message, args.timeout):
            append_event_log(args.log_file, 'SENT', message)
            return 0
        append_event_log(args.log_file, 'SEND_FAILED', message)
        print('No se pudo enviar la prueba a Telegram.', file=sys.stderr)
        return 1

    context_fn = (
        (lambda: build_diagnostic_context(args.logs_dir, stale_seconds=args.supervisor_stale_seconds))
        if args.logs_dir else None
    )
    on_delivery = (
        (lambda message, ok: append_event_log(args.log_file, 'SENT' if ok else 'SEND_FAILED', message))
        if args.log_file else None
    )
    state = Incidents(
        args.failures,
        lambda message: telegram(token, chat, message, args.timeout),
        repeat_intervals=args.repeat_intervals,
        context_fn=context_fn,
        on_delivery=on_delivery,
    )
    l2_progress = RecorderProgress('current_session_diffs', 'recorder_stalled', 'recorder_unknown')
    hf_progress = RecorderProgress('current_session_snapshots', 'hf_recorder_stalled', 'hf_recorder_unknown')
    heartbeat = DailyHeartbeat(args.heartbeat_hours)
    sessions_dir = args.sessions_dir or (
        os.path.join(args.logs_dir, 'sessions') if args.logs_dir else ''
    )
    session_alerts = (
        SessionAlerts(
            entry_hold_seconds=args.entry_hold_seconds,
            stale_seconds=args.session_stale_seconds,
        )
        if sessions_dir else None
    )
    try:
        while True:
            hot = read_json(base + '/api/health/hot-path', args.timeout)
            recorder = read_json(base + '/api/recorder/depth-l2-raw/status', args.timeout) if args.expect_l2_recorder else None
            hf_recorder = read_json(base + '/api/recorder/depth-hf/status', args.timeout) if args.expect_hf_recorder else None
            result = classify(hot, recorder, args.expect_l2_recorder, hf_recorder=hf_recorder, expect_hf_recorder=args.expect_hf_recorder)
            if args.expect_l2_recorder and isinstance(recorder, dict) and recorder.get('running') is True:
                l2_result = l2_progress.observe(recorder)
                if l2_result == 'recorder_baseline':
                    l2_result = 'recorder_stalled' if state.incident == 'recorder_stalled' else 'ok'
                if result == 'ok':
                    result = l2_result
            elif args.expect_l2_recorder:
                l2_progress.previous = None
            if args.expect_hf_recorder and isinstance(hf_recorder, dict) and hf_recorder.get('running') is True:
                hf_result = hf_progress.observe(hf_recorder)
                if hf_result == 'recorder_baseline':
                    hf_result = 'hf_recorder_stalled' if state.incident == 'hf_recorder_stalled' else 'ok'
                if result == 'ok':
                    result = hf_result
            elif args.expect_hf_recorder:
                hf_progress.previous = None
            if result == 'ok' and args.logs_dir:
                sup_status = check_supervisor(read_supervisor_state(args.logs_dir), stale_seconds=args.supervisor_stale_seconds)
                if sup_status != 'ok':
                    result = sup_status
            if result == 'ok' and args.expect_indicator_node:
                result = classify_node(read_json('http://127.0.0.1:8002/health', args.timeout), stale_seconds=args.indicator_node_stale_seconds)
            state.observe(result)
            if session_alerts is not None:
                for session_message in session_alerts.observe(sessions_dir, time.time()):
                    state.enqueue(session_message)
                for _ in range(len(state.queue)):
                    pending_before = len(state.queue)
                    state.flush_one()
                    if len(state.queue) == pending_before:
                        break
            due_now = heartbeat.due()
            if due_now is not None:
                had_pending = bool(state.queue)
                hb_msg = _format_heartbeat(
                    due_now, state, hf_recorder, recorder, args.logs_dir, args.supervisor_stale_seconds,
                    current_result=result,
                )
                state.enqueue(hb_msg)
                if not had_pending:
                    state.flush_one()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
