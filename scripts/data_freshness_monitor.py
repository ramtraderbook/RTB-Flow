"""Optional read-only Data monitor; no application imports or process control."""
import argparse
from collections import deque
from datetime import datetime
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


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def classify(hot, recorder, expect_recorder):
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
    return 'ok'


class RecorderProgress:
    def __init__(self):
        self.previous = None

    def observe(self, recorder):
        counter = recorder.get('current_session_diffs') if isinstance(recorder, dict) else None
        session = recorder.get('recording_since') if isinstance(recorder, dict) else None
        try:
            if not isinstance(session, str) or not session:
                raise ValueError
            datetime.fromisoformat(session)
        except ValueError:
            self.previous = None
            return 'recorder_unknown'
        if isinstance(counter, bool) or not isinstance(counter, int) or counter < 0:
            self.previous = None
            return 'recorder_unknown'
        previous = self.previous
        self.previous = (session, counter)
        if previous is None or previous[0] != session or counter < previous[1]:
            return 'recorder_baseline'
        if counter == previous[1]:
            return 'recorder_stalled'
        return 'ok'


class Incidents:
    def __init__(self, threshold, sender):
        self.threshold = threshold
        self.sender = sender
        self.count = 0
        self.incident = None
        self.queue = deque()

    def enqueue(self, message):
        if len(self.queue) >= 128:
            print('Monitor notification queue full; notification dropped', file=sys.stderr)
            return
        self.queue.append(message)

    def observe(self, result):
        if result == 'recorder_baseline':
            result = 'recorder_stalled' if self.incident == 'recorder_stalled' else 'ok'
        if result == 'ok':
            if self.incident is not None:
                self.enqueue('RECOVERY: ' + self.incident)
            self.count = 0
            self.incident = None
        else:
            self.count += 1
            if self.count >= self.threshold and self.incident is None:
                self.incident = result
                self.enqueue('ALERT: ' + result)
        if self.queue and self.sender(self.queue[0]):
            self.queue.popleft()


def read_json(url, timeout):
    try:
        with OPENER.open(url, timeout=timeout) as response:
            return json.loads(response.read(65537))
    except (OSError, ValueError, http.client.HTTPException):
        return None


def telegram(token, chat, message, timeout):
    data = urllib.parse.urlencode({'chat_id': chat, 'text': message}).encode()
    request = urllib.request.Request('https://api.telegram.org/bot' + token + '/sendMessage', data=data, method='POST')
    try:
        with OPENER.open(request, timeout=timeout) as response:
            return json.loads(response.read(65537)).get('ok') is True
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


def main():
    parser = argparse.ArgumentParser(description='Read-only Data health monitor; credentials from environment or env file.')
    parser.add_argument('--base-url', default='http://127.0.0.1:8000', help='Loopback Data API origin')
    parser.add_argument('--interval', type=positive, default=30, help='Seconds between polls (default 30)')
    parser.add_argument('--timeout', type=positive, default=5, help='HTTP timeout seconds (default 5)')
    parser.add_argument('--failures', type=int, default=3, help='Consecutive failed polls before alert (default 3)')
    parser.add_argument('--expect-l2-recorder', action='store_true', help='Alert if L2 raw recorder is stopped, unknown, or not progressing')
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
        result = classify(hot, recorder, args.expect_l2_recorder)
        status = 'sana' if result == 'ok' else result
        message = f'✅ RTB-Flow monitor: prueba de alerta. Data: {status}'
        if telegram(token, chat, message, args.timeout):
            return 0
        print('No se pudo enviar la prueba a Telegram.', file=sys.stderr)
        return 1
    state = Incidents(args.failures, lambda message: telegram(token, chat, message, args.timeout))
    progress = RecorderProgress()
    try:
        while True:
            hot = read_json(base + '/api/health/hot-path', args.timeout)
            recorder = read_json(base + '/api/recorder/depth-l2-raw/status', args.timeout) if args.expect_l2_recorder else None
            result = classify(hot, recorder, args.expect_l2_recorder)
            if args.expect_l2_recorder and isinstance(recorder, dict) and recorder.get('running') is True:
                recorder_result = progress.observe(recorder)
                if result == 'ok':
                    result = recorder_result
            elif args.expect_l2_recorder:
                progress.previous = None
            state.observe(result)
            time.sleep(args.interval)
    except KeyboardInterrupt:
        return 0


if __name__ == '__main__':
    raise SystemExit(main())
