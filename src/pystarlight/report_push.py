"""Hand an analysis to PySyzygos' observation GUI: the report (`push_report`: Tangra's JSON report
`<movie>.report.json` with the light curve, the analysis log and the plots, multipart
`POST /api/obs/v1/report`, docs/observation_interface.md 2c / 3) or, for a PySyzygos without that
route and for the inbox / queue, the `<movie>.event.json` (`push_with`, below).

NEW CODE. PySyzygos (`pysyzygos gui-observation`, port 8088; its docs/observation_interface.md
section 3) takes the event.json and opens the report of the matching favorite.

The usual setup: the videos are copied to the computer that runs PySyzygos and analysed there.
The connection then needs no configuration: the observation GUI writes, at every start, a
connection file (readable by the user only), which `connection()` reads:

    Linux    ~/.config/pysyzygos/observation_api.json   (or $XDG_CONFIG_HOME/pysyzygos/)
    macOS    ~/Library/Application Support/PySyzygos/observation_api.json
    Windows  %APPDATA%\\PySyzygos\\observation_api.json

    {"app", "version", "url": "http://127.0.0.1:8088", "send": ".../api/obs/v1/analysis",
     "inbox": "<data folder>/observations/inbox", "data_folder", "token": "pyobs_...", ...}

    POST <send>     body: the event.json, Authorization: Bearer <token>
      -> 200 {"ok": true, "file", "asteroid", "date", "favorites": [...], "msg"}
         400 not an analysis, 401 key missing or wrong, 413 too large (20 MB)
    GET  <url>/api/obs/v1/      status (no key needed): {"ok", "version", "inbox": n}

Connection refused (the GUI is not running): the event.json is copied into its `inbox`
(temporary name, then renamed); PySyzygos lists it at its next start. A PySyzygos on another
computer (rare): [pysyzygos_observations] url / token (and $PYSYZYGOS_OBS_URL /
$PYSYZYGOS_OBS_TOKEN) override the file; not reached, the file is queued in
~/.cache/pystarlight/outbox and sent with the next one. Standard library only. The token is
never printed or put into a message.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

MAX_BYTES = 20 * 1024 * 1024
ERRORS = {400: 'not an analysis', 401: 'token refused (pysyzygos gui --new-token PyStarLight)',
          403: 'not allowed', 413: 'too large (20 MB)'}


class SendError(Exception):
    """The server answered with an error (not worth queueing: sending again gives the same)."""

    def __init__(self, msg, code=None):
        """The server refused what was sent.

        Args:
            msg (str): the server's message.
            code (int | None): HTTP status.
        """
        super().__init__(msg)
        self.code = code


API_PATH = '/api/obs/v1/analysis'
REPORT_PATH = '/api/obs/v1/report'      # the Tangra JSON report + light curve + log + plots (multipart)


def connection_file() -> Path:
    """Where PySyzygos' observation GUI writes its connection file on this computer.

    Returns:
        pathlib.Path: .../PySyzygos/observation_api.json (per platform; may not exist).
    """
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'PySyzygos' / 'observation_api.json'
    if os.name == 'nt':
        return Path(os.environ.get('APPDATA') or Path.home()) / 'PySyzygos' / 'observation_api.json'
    base = os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config'
    return Path(base) / 'pysyzygos' / 'observation_api.json'


def load_connection(path=None) -> dict | None:
    """The connection file as a dict.

    Args:
        path (str | os.PathLike | None): the file; None: connection_file().

    Returns:
        dict | None: its content; None when there is none (or it is not readable).
    """
    p = Path(path) if path else connection_file()
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def connection(cfg: dict | None = None) -> dict:
    """How to reach PySyzygos.

    The config's url (or $PYSYZYGOS_OBS_URL) wins over the connection file; without either, source
    'none'.

    Args:
        cfg (dict | None): the configuration; None: the private config.

    Returns:
        dict: {'source': 'config' | 'file' | 'none', 'url', 'send', 'token', 'inbox', 'auto_send',
        'file'}.
    """
    if cfg is None:
        from .config import load
        cfg = load()
    sec = (cfg or {}).get('pysyzygos_observations') or {}
    out = {'source': 'none', 'url': '', 'send': '', 'token': '',
           'auto_send': bool(sec.get('auto_send', False)),
           'inbox': os.path.expanduser(str(sec['inbox'])) if sec.get('inbox') else '',
           'file': str(connection_file())}
    url = (os.environ.get('PYSYZYGOS_OBS_URL') or sec.get('url') or '').strip()
    token = (os.environ.get('PYSYZYGOS_OBS_TOKEN') or sec.get('token') or '').strip()
    if url:
        out.update(source='config', url=url, send=url.rstrip('/') + API_PATH, token=token)
        return out
    f = load_connection()
    if f and f.get('url'):
        out.update(source='file', url=str(f['url']), token=token or str(f.get('token') or ''),
                   send=str(f.get('send') or str(f['url']).rstrip('/') + API_PATH))
        out['inbox'] = out['inbox'] or str(f.get('inbox') or '')
    return out


def no_connection_message(conn: dict) -> str:
    """The message when PySyzygos cannot be reached and there is no inbox.

    Args:
        conn (dict): from connection().

    Returns:
        str: what to do.
    """
    return (f"PySyzygos' observation GUI has never run on this computer (no {conn['file']}): start "
            "'pysyzygos gui-observation' once, or for one on another computer set "
            "[pysyzygos_observations] url / token")


def settings(cfg: dict | None = None) -> tuple[str, str, bool]:
    """URL, token and auto_send of connection().

    Args:
        cfg (dict | None): the configuration.

    Returns:
        tuple[str, str, bool]: (url, token, auto_send).
    """
    c = connection(cfg)
    return c['url'], c['token'], c['auto_send']


def drop_in_inbox(path, inbox: str) -> Path:
    """Put the event.json into PySyzygos' inbox as it stores them itself.

    Named '<created stamp>_<movie>.event.json', written under a temporary name and renamed (atomic).

    Args:
        path (str | os.PathLike): the event.json.
        inbox (str): the inbox folder (created).

    Returns:
        pathlib.Path: the file in the inbox.
    """
    js = json.loads(Path(path).read_text())
    d = Path(inbox)
    d.mkdir(parents=True, exist_ok=True)
    stamp = re.sub(r'\D', '', str(js.get('created_utc') or ''))[:14]
    name = Path(path).name
    dest = d / (f'{stamp}_{name}' if stamp else name)
    fd, tmp = tempfile.mkstemp(prefix='pystarlight-', dir=d, suffix='.tmp')
    with os.fdopen(fd, 'wb') as f:
        f.write(Path(path).read_bytes())
    os.replace(tmp, dest)
    return dest


def outbox() -> Path:
    """Folder of event files waiting to be sent: ~/.cache/pystarlight/outbox.

    Returns:
        pathlib.Path: the folder (may not exist).
    """
    return Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'pystarlight' / 'outbox'


def _request(url: str, token: str, path: str = '', body: bytes | None = None, timeout: float = 10.0,
             content_type: str = 'application/json') -> dict:
    headers = {'Accept': 'application/json'}
    if body is not None:
        headers['Content-Type'] = content_type
    if token:
        headers['Authorization'] = f'Bearer {token}'
    req = urllib.request.Request(url.rstrip('/') + path, data=body, headers=headers,
                                 method='POST' if body is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            msg = json.load(e).get('msg', '')
        except Exception:
            msg = ''
        raise SendError(f'PySyzygos answered {e.code}: {ERRORS.get(e.code, e.reason)}'
                        + (f' ({msg})' if msg else ''), e.code) from None
    except ValueError:
        raise SendError('PySyzygos answered, but not with JSON') from None


def status(url: str, token: str = '', timeout: float = 5.0) -> dict:
    """GET /api/obs/v1/ of the observation server.

    Args:
        url (str): server URL.
        token (str): access token.
        timeout (float): seconds.

    Returns:
        dict: {"ok", "version", "inbox"}.
    """
    return _request(url, token, '/api/obs/v1/', timeout=timeout)


def send(path, url: str, token: str = '', timeout: float = 10.0, send_url: str = '') -> dict:
    """POST one event.json to send_url, else url + /api/obs/v1/analysis.

    Args:
        path (str | os.PathLike): the event.json (at most 20 MB, must be JSON).
        url (str): server URL.
        token (str): access token.
        timeout (float): seconds.
        send_url (str): full URL to post to, if the server named one.

    Returns:
        dict: the server's answer.

    Raises:
        SendError: the server said no.
        OSError: no server, timeout.
        ValueError: no url, too large, or not JSON.
    """
    if not url:
        raise ValueError('no PySyzygos observation server: set [pysyzygos_observations] url')
    body = Path(path).read_bytes()
    if len(body) > MAX_BYTES:
        raise ValueError(f'{Path(path).name}: larger than 20 MB')
    json.loads(body)                        # only JSON goes out
    if send_url:
        return _request(send_url, token, '', body, timeout)
    return _request(url, token, API_PATH, body, timeout)


def queue(path) -> Path:
    """Keep a copy in the outbox, to send later.

    Args:
        path (str | os.PathLike): the event.json.

    Returns:
        pathlib.Path: the copy.
    """
    box = outbox()
    box.mkdir(parents=True, exist_ok=True)
    dest = box / Path(path).name
    shutil.copyfile(path, dest)
    return dest


def send_queued(url: str, token: str = '', timeout: float = 10.0) -> list[str]:
    """Send what waits in the outbox, oldest first.

    Stops at the first file the server cannot be reached for; a file the server refuses stays
    (renamed .refused).

    Args:
        url (str): server URL.
        token (str): access token.
        timeout (float): seconds per file.

    Returns:
        list[str]: the names sent.
    """
    box = outbox()
    sent = []
    if not box.is_dir():
        return sent
    for p in sorted(box.glob('*.json'), key=lambda p: p.stat().st_mtime):
        try:
            send(p, url, token, timeout)
        except OSError:
            break
        except (SendError, ValueError):
            p.rename(p.with_suffix('.refused'))
            continue
        p.unlink()
        sent.append(p.name)
    return sent


def push_with(path, conn: dict, timeout: float = 10.0) -> str:
    """push() with a connection() dict.

    Args:
        path (str | os.PathLike): the event.json.
        conn (dict): from connection().
        timeout (float): seconds.

    Returns:
        str: a line for the status bar.
    """
    if conn['source'] == 'none' and not conn['inbox']:
        return 'not sent: ' + no_connection_message(conn)
    return push(path, conn['url'], conn['token'], timeout, conn['inbox'], conn['send'])


def push(path, url: str, token: str = '', timeout: float = 10.0, inbox: str = '', send_url: str = '') -> str:
    """Send the queued files and this one.

    When the server is not reached: into the inbox folder if given, else queued.

    Args:
        path (str | os.PathLike): the event.json.
        url (str): server URL.
        token (str): access token.
        timeout (float): seconds.
        inbox (str): PySyzygos' inbox folder, if known.
        send_url (str): full URL to post to, if the server named one.

    Returns:
        str: a line for the status bar.
    """
    try:
        if not url:
            raise ConnectionRefusedError('no url')
        earlier = send_queued(url, token, timeout)
        answer = send(path, url, token, timeout, send_url)
    except OSError as e:
        reason = getattr(e, 'reason', e)
        if inbox:
            dest = drop_in_inbox(path, inbox)
            return (f'PySyzygos not running ({reason}): copied to the inbox as {dest.name} '
                    '(listed at its next start)')
        if not url:
            return 'not sent: no PySyzygos url and no inbox'
        dest = queue(path)
        return f'PySyzygos not reached ({reason}): queued in {dest.parent}'
    except (SendError, ValueError) as e:
        return f'not sent: {e}'
    msg = answer.get('msg') or ('received' if answer.get('ok') else 'not accepted')
    more = f' (+{len(earlier)} queued)' if earlier else ''
    return f'sent {Path(path).name} to PySyzygos{more}: {msg}'


# ------------------------------------------------------------------ the report (planned route)
def multipart(parts) -> tuple[bytes, str]:
    """multipart/form-data of file parts.

    Args:
        parts (Iterable[tuple[str, str, str, bytes]]): (field, file name, content type, bytes).

    Returns:
        tuple[bytes, str]: (body, Content-Type header value).
    """
    boundary = 'pystarlight-' + os.urandom(12).hex()
    out = bytearray()
    for field, name, ctype, data in parts:
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                f'filename="{name}"\r\nContent-Type: {ctype}\r\n\r\n').encode()
        out += data + b'\r\n'
    out += f'--{boundary}--\r\n'.encode()
    return bytes(out), f'multipart/form-data; boundary={boundary}'


def report_parts(report, lightcurve=None, log=None, attachments=()) -> list:
    """The parts of POST /api/obs/v1/report: report (JSON), lightcurve (.csv), log (.txt), plots.

    Attachments that would take the whole past MAX_BYTES are left out.

    Args:
        report (str | os.PathLike): the JSON report.
        lightcurve (str | os.PathLike | None): the light-curve CSV.
        log (str | os.PathLike | None): the analysis log.
        attachments (Iterable): figure files (.png, .pdf, .svg, .jpg).

    Returns:
        list[tuple[str, str, str, bytes]]: the parts for multipart().

    Raises:
        ValueError: report, light curve and log alone past 20 MB, or the report not JSON.
    """
    body = Path(report).read_bytes()
    json.loads(body)                        # only JSON goes out as the report
    parts = [('report', Path(report).name, 'application/json', body)]
    for field, p, ctype in (('lightcurve', lightcurve, 'text/csv'), ('log', log, 'text/plain')):
        if p and Path(p).is_file():
            parts.append((field, Path(p).name, ctype, Path(p).read_bytes()))
    size = sum(len(x[3]) for x in parts)
    if size > MAX_BYTES:
        raise ValueError(f'{Path(report).name} with its light curve and log: larger than 20 MB')
    types = {'.png': 'image/png', '.pdf': 'application/pdf', '.svg': 'image/svg+xml', '.jpg': 'image/jpeg'}
    for p in attachments:
        p = Path(p)
        if not p.is_file() or size + p.stat().st_size > MAX_BYTES:
            continue
        data = p.read_bytes()
        size += len(data)
        parts.append(('attachment', p.name, types.get(p.suffix.lower(), 'application/octet-stream'), data))
    return parts


def send_report(url: str, token: str, report, lightcurve=None, log=None, attachments=(),
                timeout: float = 30.0) -> dict:
    """POST the report with its files to url + /api/obs/v1/report.

    Args:
        url (str): server URL.
        token (str): access token.
        report (str | os.PathLike): the JSON report.
        lightcurve (str | os.PathLike | None): the light-curve CSV.
        log (str | os.PathLike | None): the analysis log.
        attachments (Iterable): figure files.
        timeout (float): seconds.

    Returns:
        dict: the server's answer (ok, file, asteroid, date, favorites, missing).

    Raises:
        SendError: the server said no.
        OSError: no server, timeout.
        ValueError: no url, too large, or not JSON.
    """
    if not url:
        raise ValueError('no PySyzygos observation server: set [pysyzygos_observations] url')
    body, ctype = multipart(report_parts(report, lightcurve, log, attachments))
    return _request(url, token, REPORT_PATH, body, timeout, content_type=ctype)


def push_report(event_path, conn: dict, report=None, lightcurve=None, log=None, attachments=(),
                timeout: float = 30.0) -> str:
    """The report to PySyzygos, else the event.json as before.

    POST /api/obs/v1/report with the light curve, the log and the plots. A PySyzygos without that
    route yet (404 / 405), one that is not running, or no report file: the event.json goes through
    push_with (analysis route, inbox, queue).

    Args:
        event_path (str | os.PathLike): the event.json.
        conn (dict): from connection().
        report (str | os.PathLike | None): the JSON report.
        lightcurve (str | os.PathLike | None): the light-curve CSV.
        log (str | os.PathLike | None): the analysis log.
        attachments (Iterable): figure files.
        timeout (float): seconds.

    Returns:
        str: a line for the status bar.
    """
    if report and Path(report).is_file() and conn.get('url'):
        try:
            answer = send_report(conn['url'], conn['token'], report, lightcurve, log, attachments, timeout)
        except SendError as e:
            if e.code not in (404, 405):
                return f'not sent: {e}'
        except ValueError as e:
            return f'not sent: {e}'
        except OSError:
            pass                            # not running: push_with copies the event.json to the inbox
        else:
            msg = answer.get('msg') or ('received' if answer.get('ok') else 'not accepted')
            left = answer.get('missing') or []
            return (f'sent {Path(report).name} to PySyzygos: {msg}'
                    + (f"; to complete there: {', '.join(left)}" if left else ''))
    return push_with(event_path, conn, timeout)
