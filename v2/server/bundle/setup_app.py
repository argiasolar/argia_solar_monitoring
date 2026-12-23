#!/usr/bin/env python3
"""ARGIA report access manager.

Runs on 127.0.0.1:8511; nginx proxies /setup/ to it behind admin basic auth
(/opt/argia/auth/admin.htpasswd). This app never authenticates anyone itself -
nginx does. It only manages the user database and regenerates the per-area
htpasswd files nginx reads:

  /opt/argia/auth/all.htpasswd        every user           -> landing page /
  /opt/argia/auth/financial.htpasswd  financial report     -> /financial/
  /opt/argia/auth/<plant>.htpasswd    one plant page       -> /<plant>/
  /opt/argia/auth/capex.htpasswd      CAPEX overview       -> /capex/
  /opt/argia/auth/admin.htpasswd      admins               -> /setup/

Levels: 'argia' = access to everything (employees); 'custom' = listed areas only.
Admins additionally reach /setup/. Passwords are bcrypt-hashed (htpasswd -B),
never stored in plain text; a generated password is shown exactly once.
"""
import glob
import gzip
import html
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time as _time
import datetime as _dt

from flask import Flask, request, make_response, redirect

sys_dir = os.path.dirname(os.path.abspath(__file__))
import sys
sys.path.insert(0, sys_dir)
from plain_text import plain                    # noqa: E402  (v262)
try:
    from argia_logo import LOGO_ALT, LOGO_URI
except ImportError:
    LOGO_URI = ''
    LOGO_ALT = 'ARGIA'
import setup_catalog as cat          # v200: the admin catalog (pure helpers)

AUTH_DIR = os.environ.get('ARGIA_AUTH_DIR', '/opt/argia/auth')
DB_PATH = os.path.join(AUTH_DIR, 'users.db')
LEGACY_HTPASSWD = '/opt/argia/.htpasswd'
NGINX_GROUP = os.environ.get('ARGIA_NGINX_GROUP', 'www-data')

PLANTS = ['gto1', 'mex1', 'mex2', 'nl1', 'slp1', 'slp2',
          'gto2', 'qro1', 'nl2', 'mex3', 'tam1', 'gto3', 'slp3']
AREAS = ['financial'] + PLANTS + ['capex', 'monitoring', 'ppa_report']   # v374: as auth_core.AREAS
AREA_LABEL = {'financial': 'Financial Report', 'capex': 'CAPEX overview',
              'monitoring': 'Live monitoring portal',
              'ppa_report': 'PPA monthly report',
              **{p: p.upper() + ' plant page' for p in PLANTS}}

app = Flask(__name__)


@app.after_request
def _no_em_dash(r):
    """v262: no em dash leaves this app - whatever a stored note says."""
    if r.mimetype == 'text/html' and not r.direct_passthrough:
        r.set_data(plain(r.get_data(as_text=True)))
    return r


def _csrf_token():
    """Persist the CSRF token across app restarts - otherwise every deploy
    silently breaks forms in already-open setup tabs (live incident 2026-08-26:
    a user creation was lost that way)."""
    os.makedirs(AUTH_DIR, exist_ok=True)
    p = os.path.join(AUTH_DIR, 'csrf_token')
    try:
        tok = open(p).read().strip()
        if re.fullmatch(r'[0-9a-f]{32}', tok):
            return tok
    except OSError:
        pass
    tok = secrets.token_hex(16)
    with open(p, 'w') as fh:
        fh.write(tok)
    os.chmod(p, 0o600)
    return tok


CSRF = _csrf_token()

# ---------------- usage statistics (from nginx access logs) ----------------
LOG_GLOBS = os.environ.get(
    'ARGIA_LOG_GLOBS',
    '/var/log/nginx/portal.argia.com.mx-access.log*;'
    '/var/log/nginx/report.argia.com.mx-access.log*;'
    '/var/log/nginx/monitoring.argia.com.mx/monitoring.argia.com.mx-access.log*'
).split(';')
SESSION_GAP = 30 * 60          # a >30 min silence starts a new session ("login")
_last_refresh = [0.0]

MONTHS = {m: i + 1 for i, m in enumerate(
    ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'])}
# combined format, optionally prefixed with the vhost name ("timed" format)
RE_LINE = re.compile(
    r'^(?:[\w.\-:]+ )?(\S+) - (\S+) \[(\d{2})/(\w{3})/(\d{4}):(\d{2}):(\d{2}):(\d{2})'
    r' [^\]]*\] "\w+ ([^ "]*)[^"]*" (\d{3})')


def _parse_logs():
    """-> (hits: {user: [epoch,...]}, fails: {user: count}) from all log files."""
    import calendar
    hits, fails = {}, {}
    for pattern in LOG_GLOBS:
        for path in glob.glob(pattern.strip()):
            opener = gzip.open if path.endswith('.gz') else open
            try:
                with opener(path, 'rt', errors='replace') as fh:
                    for ln in fh:
                        m = RE_LINE.match(ln)
                        if not m:
                            continue
                        user = m.group(2)
                        if user == '-':
                            continue
                        status = m.group(10)
                        if status == '401':
                            fails[user] = fails.get(user, 0) + 1
                            continue
                        if status[0] not in '23' or m.group(9).startswith('/favicon'):
                            continue
                        ts = calendar.timegm((
                            int(m.group(5)), MONTHS.get(m.group(4), 1), int(m.group(3)),
                            int(m.group(6)), int(m.group(7)), int(m.group(8)), 0, 0, 0))
                        hits.setdefault(user, []).append(ts)
            except OSError:
                continue
    return hits, fails


def refresh_stats(force=False):
    """Sessionize log hits and persist per-(user, day) aggregates in SQLite.
    Days present in the current logs are recomputed; older days persist."""
    if not force and _time.time() - _last_refresh[0] < 300:
        return
    _last_refresh[0] = _time.time()
    hits, fails = _parse_logs()
    c = db()
    c.execute('''CREATE TABLE IF NOT EXISTS usage_daily(
        username TEXT NOT NULL, day TEXT NOT NULL,
        requests INTEGER NOT NULL DEFAULT 0, sessions INTEGER NOT NULL DEFAULT 0,
        minutes REAL NOT NULL DEFAULT 0, fails INTEGER NOT NULL DEFAULT 0,
        last_ts INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (username, day))''')
    agg = {}   # (user, day) -> [requests, sessions, minutes, last_ts]
    for user, ts_list in hits.items():
        ts_list.sort()
        start = prev = ts_list[0]
        spans = []
        for ts2 in ts_list[1:]:
            if ts2 - prev > SESSION_GAP:
                spans.append((start, prev))
                start = ts2
            prev = ts2
        spans.append((start, prev))
        for s, e in spans:
            day = _time.strftime('%Y-%m-%d', _time.gmtime(s))
            a = agg.setdefault((user, day), [0, 0, 0.0, 0])
            a[1] += 1
            a[2] += max((e - s) / 60.0, 1.0)
            a[3] = max(a[3], e)
        for ts2 in ts_list:
            day = _time.strftime('%Y-%m-%d', _time.gmtime(ts2))
            a = agg.setdefault((user, day), [0, 0, 0.0, 0])
            a[0] += 1
            a[3] = max(a[3], ts2)
    today = _time.strftime('%Y-%m-%d', _time.gmtime())
    for user, n in fails.items():
        a = agg.setdefault((user, today), [0, 0, 0.0, 0])
    for (user, day), a in agg.items():
        c.execute('INSERT INTO usage_daily(username,day,requests,sessions,minutes,fails,last_ts) '
                  'VALUES(?,?,?,?,?,?,?) ON CONFLICT(username,day) DO UPDATE SET '
                  'requests=excluded.requests, sessions=excluded.sessions, '
                  'minutes=excluded.minutes, last_ts=excluded.last_ts',
                  (user, day, a[0], a[1], round(a[2], 1), 0, a[3]))
    for user, n in fails.items():
        c.execute('UPDATE usage_daily SET fails=? WHERE username=? AND day=?',
                  (n, user, today))
    c.commit()
    c.close()


def stats_table(org=None):
    refresh_stats()
    c = db()
    known = {r[0] for r in c.execute('SELECT username FROM users')}
    rows = c.execute(
        'SELECT username, count(DISTINCT day), sum(requests), sum(sessions), '
        'sum(minutes), sum(fails), max(last_ts) FROM usage_daily '
        'GROUP BY username ORDER BY max(last_ts) DESC').fetchall()
    if org:
        mine = {r[0] for r in c.execute('SELECT username FROM users WHERE org=?', (org,))}
        rows = [r for r in rows if r[0] in mine]
    c.close()
    out = ['<div class="card"><h2 data-en="Usage statistics" data-es="Estadísticas de uso">Usage statistics</h2>',
           '<p class="note" data-en="Derived from web-server logs. A login = a session of requests separated by 30+ min of silence; time = summed session length. Log rotation limits full history."',
           ' data-es="Derivado de los logs del servidor. Un acceso = sesión separada por 30+ min; tiempo = duración sumada de sesiones. La rotación de logs limita el histórico.">',
           'Derived from web-server logs. A login = a session of requests separated by 30+ min of silence; time = summed session length. Log rotation limits full history.</p>'
           '<p class="note" data-en="\'no account\' = this name was typed at the login prompt but no such user exists - a failed attempt, a typo, or a deleted account\'s history."'
           ' data-es="\'sin cuenta\' = este nombre se escribió en el login pero el usuario no existe - intento fallido, error de tipeo o historial de una cuenta eliminada.">'
           "'no account' = this name was typed at the login prompt but no such user exists - a failed attempt, a typo, or a deleted account's history.</p>",
           '<table><tr><th data-en="User" data-es="Usuario">User</th>'
           '<th data-en="Last seen (UTC)" data-es="Última vez (UTC)">Last seen (UTC)</th>'
           '<th class="num" data-en="Active days" data-es="Días activos">Active days</th>'
           '<th class="num" data-en="Logins" data-es="Accesos">Logins</th>'
           '<th class="num" data-en="Time in app" data-es="Tiempo en la app">Time in app</th>'
           '<th class="num" data-en="Page views" data-es="Páginas vistas">Page views</th>'
           '<th class="num" data-en="Failed logins" data-es="Accesos fallidos">Failed</th></tr>']
    for u, days, reqs, sess, mins, fl, last in rows:
        mins = mins or 0
        hh, mm = int(mins // 60), int(mins % 60)
        seen = _time.strftime('%Y-%m-%d %H:%M', _time.gmtime(last)) if last else ' - '
        badge = '' if u in known else (' <span class="pill adm" data-en="no account" '
                                       'data-es="sin cuenta">no account</span>')
        out.append(f'<tr><td><b>{html.escape(u)}</b>{badge}</td><td>{seen}</td>'
                   f'<td class="num">{days}</td><td class="num">{sess or 0}</td>'
                   f'<td class="num">{hh}h {mm:02d}m</td><td class="num">{reqs or 0}</td>'
                   f'<td class="num">{fl or 0}</td></tr>')
    out.append('</table></div>')
    return ''.join(out)


def db():
    c = sqlite3.connect(DB_PATH)
    c.execute('''CREATE TABLE IF NOT EXISTS users(
        username TEXT PRIMARY KEY, hash TEXT NOT NULL,
        level TEXT NOT NULL DEFAULT 'custom', reports TEXT NOT NULL DEFAULT '',
        is_admin INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL DEFAULT (datetime('now')))''')
    for ddl in ('ALTER TABLE users ADD COLUMN disabled INTEGER NOT NULL DEFAULT 0',
                "ALTER TABLE users ADD COLUMN org TEXT NOT NULL DEFAULT ''",
                'ALTER TABLE users ADD COLUMN plant_admin INTEGER NOT NULL DEFAULT 0',
                # who the account belongs to - shown in the header of
                # every page so nobody has to guess who is signed in
                "ALTER TABLE users ADD COLUMN first_name TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE users ADD COLUMN last_name TEXT NOT NULL DEFAULT ''",
                "ALTER TABLE users ADD COLUMN email TEXT NOT NULL DEFAULT ''",
                # v209: the person's language (portal greeting, default
                # for every page; the You menu writes it)
                "ALTER TABLE users ADD COLUMN lang TEXT NOT NULL DEFAULT 'en'"):
        try:
            c.execute(ddl)
        except sqlite3.OperationalError:
            pass
    return c


def psql(sql):
    """Run SQL against the reporting DB (argia_mont). Returns stdout or raises."""
    r = subprocess.run(['runuser', '-u', 'postgres', '--', 'psql', '-d', 'argia_mont',
                        '-v', 'ON_ERROR_STOP=1', '-q', '-t', '-A', '-F', '\t'],
                       input=sql, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-400:])
    return r.stdout


def actor():
    """(username, is_global_admin, org) of the logged-in person, from the
    basic-auth identity nginx forwards. Unknown/no-rights users get (u, False, None)."""
    u = (request.headers.get('X-Remote-User') or '').strip()
    c = db()
    row = c.execute('SELECT is_admin, plant_admin, org, disabled FROM users '
                    'WHERE username=?', (u,)).fetchone()
    c.close()
    if not row or row[3]:
        return u, False, None
    if row[0]:
        return u, True, None
    if row[1] and row[2]:
        return u, False, row[2]
    return u, False, None


def active_admins(c):
    return [r[0] for r in
            c.execute('SELECT username FROM users WHERE is_admin=1 AND disabled=0')]


# Generated passwords are read off a screen and retyped by hand or
# dictated over the phone, so the alphabet drops every glyph pair that
# is ambiguous in common fonts: l/I/1, O/0, and the URL-safe '-_' that
# vanish at the end of a copied line. 57 symbols x 14 chars = ~81 bits,
# a shade more than the token_urlsafe(10) it replaces.
PW_ALPHABET = ('abcdefghijkmnopqrstuvwxyz'
               'ABCDEFGHJKLMNPQRSTUVWXYZ'
               '23456789')
PW_LENGTH = 14


def make_password(n=PW_LENGTH):
    return ''.join(secrets.choice(PW_ALPHABET) for _ in range(n))


def display_name(first, last, username):
    """'Eduardo Ramirez' when we know it, else the username. Never
    empty - this string is what identifies the session on screen."""
    full = ' '.join(p for p in ((first or '').strip(),
                                (last or '').strip()) if p)
    return full or (username or '')


def clean_name(raw, limit=60):
    return re.sub(r'\s+', ' ', (raw or '').strip())[:limit]


def clean_email(raw):
    e = (raw or '').strip().lower()[:120]
    return e if (not e or re.fullmatch(r'[^@\s]+@[^@\s.]+\.[^@\s]+', e)) \
        else ''


def profile_of(username):
    """(display name, email, is_admin) for a username; blanks if gone."""
    c = db()
    row = c.execute('SELECT first_name,last_name,email,is_admin,level'
                    ' FROM users WHERE username=?',
                    (username,)).fetchone()
    c.close()
    if not row:
        return username, '', 0, ''
    return (display_name(row[0], row[1], username), row[2], row[3],
            row[4])


def verify_pw(user, pw):
    """True when pw matches the user's stored hash.

    bcrypt when the library is present (the hashes htpasswd -B writes
    are $2y$, which it accepts); otherwise htpasswd -vb, which also
    covers the apr1 fallback hashes. python's crypt module is gone in
    3.13, so there is no stdlib path here."""
    if not pw or not user:
        return False
    c = db()
    row = c.execute('SELECT hash FROM users WHERE username=? '
                    'AND disabled=0', (user,)).fetchone()
    c.close()
    if not row:
        return False
    stored = row[0]
    try:
        import bcrypt
        if stored.startswith('$2'):
            return bcrypt.checkpw(pw.encode(), stored.encode())
    except Exception:                                     # noqa: BLE001
        pass
    try:
        r = subprocess.run(
            ['htpasswd', '-vb', os.path.join(AUTH_DIR, 'all.htpasswd'),
             user, pw], capture_output=True, text=True)
        return r.returncode == 0
    except FileNotFoundError:
        return False


# Wrong-current-password throttle. The page already sits behind basic
# auth, so this is not the main defence - it stops someone poking at a
# colleague's unlocked browser from grinding through guesses.
PW_FAIL_MAX = 5
PW_FAIL_WINDOW = 600.0
_PW_FAILS = {}


def pw_lock_left(user, now=None, fails=None):
    """Seconds the user must wait, 0 when not throttled."""
    fails = _PW_FAILS if fails is None else fails
    now = _time.time() if now is None else now
    n, first = fails.get(user, (0, 0.0))
    if n >= PW_FAIL_MAX and now - first < PW_FAIL_WINDOW:
        return int(PW_FAIL_WINDOW - (now - first)) + 1
    return 0


def pw_note_fail(user, now=None, fails=None):
    fails = _PW_FAILS if fails is None else fails
    now = _time.time() if now is None else now
    n, first = fails.get(user, (0, 0.0))
    if now - first >= PW_FAIL_WINDOW:
        n, first = 0, now
    fails[user] = (n + 1, first)


def pw_clear_fails(user, fails=None):
    (_PW_FAILS if fails is None else fails).pop(user, None)


def clean_username(raw):
    """Usernames are stored - and written to htpasswd - in lowercase.
    nginx compares the basic-auth username byte for byte, so 'Eduardo'
    never matches the 'eduardo' line. Normalising here keeps what the
    admin sees identical to what the user must type."""
    return (raw or '').strip().lower()


def clean_password(raw):
    """Trim surrounding whitespace. A password pasted with a trailing
    space used to be hashed WITH the space, so every later login got a
    401 while everything else looked correct (diagnosed 2026-08-28)."""
    return (raw or '').strip()


PW_MIN = 10


def password_problem(new, again, current):
    """Reason the new password is unacceptable, or None. Kept separate
    from the route so the rules are testable."""
    if not new:
        return 'Enter a new password.'
    if len(new) < PW_MIN:
        return f'Use at least {PW_MIN} characters.'
    if new != again:
        return 'The two new passwords do not match.'
    if new == current:
        return 'The new password is the same as the current one.'
    return None


def hash_pw(user, pw):
    """bcrypt via htpasswd when available, else openssl apr1 (nginx-compatible)."""
    try:
        r = subprocess.run(['htpasswd', '-nbB', user, pw],
                           capture_output=True, text=True, check=True)
        return r.stdout.strip().split(':', 1)[1]
    except (FileNotFoundError, subprocess.CalledProcessError):
        r = subprocess.run(['openssl', 'passwd', '-apr1', pw],
                           capture_output=True, text=True, check=True)
        return r.stdout.strip()


def seed():
    """First run: import the existing 'argia' user as argia-level admin."""
    c = db()
    n = c.execute('SELECT count(*) FROM users').fetchone()[0]
    if n == 0 and os.path.exists(LEGACY_HTPASSWD):
        for ln in open(LEGACY_HTPASSWD):
            if ':' in ln:
                u, h = ln.strip().split(':', 1)
                c.execute('INSERT OR IGNORE INTO users(username,hash,level,is_admin) '
                          "VALUES(?,?,'argia',1)", (u, h))
        c.commit()
    c.close()


def sync():
    """Rewrite every htpasswd file from the DB. Mode 640 root:www-data."""
    c = db()
    rows = c.execute('SELECT username,hash,level,reports,is_admin FROM users '
                     'WHERE disabled=0').fetchall()
    c.close()
    os.makedirs(AUTH_DIR, exist_ok=True)
    files = {'all': [], 'admin': []}
    for a in AREAS:
        files[a] = []
    c2 = db()
    padmins = {r[0] for r in c2.execute(
        'SELECT username FROM users WHERE plant_admin=1 AND disabled=0')}
    c2.close()
    for u, h, level, reports, adm in rows:
        line = f'{u}:{h}'
        files['all'].append(line)
        if adm or u in padmins:
            files['admin'].append(line)
        granted = AREAS if level == 'argia' else [x for x in reports.split(',') if x]
        for a in granted:
            if a in files:
                files[a].append(line)
    for name, lines in files.items():
        p = os.path.join(AUTH_DIR, f'{name}.htpasswd')
        with open(p, 'w') as fh:
            fh.write('\n'.join(lines) + ('\n' if lines else ''))
        os.chmod(p, 0o640)
        try:
            import grp
            os.chown(p, 0, grp.getgrnam(NGINX_GROUP).gr_gid)
        except (KeyError, PermissionError, OSError):
            pass


def _portal_host():
    """v210: served through portal.argia.com.mx -> the portal chrome."""
    return (request.headers.get('X-Forwarded-Host') or request.host or '').split(':')[0].startswith('portal.')


def _cfe_css():
    if _portal_drawer() != 'cfe':
        return ''
    import cfe_explorer as CX
    return CX.EXPLORER_CSS


def _portal_drawer():
    seg = (request.path or '/').strip('/').split('/')[0]
    return seg if seg in ('people', 'plants', 'finance', 'cfe', 'system') else 'people'


SETUP_PORTAL_CSS = '''
.setupbody .dnav{display:none}
.setupbody .tabbar{position:static;background:transparent;border:0;padding:0;margin:0 0 4px;gap:6px}
.setupbody .tabbar a{font-size:12.5px;padding:4px 11px;border-radius:999px;background:#fff;border:1px solid #d2d7dd;color:#41474f;font-weight:600}
.setupbody .tabbar a:hover{border-color:#05b1a9;color:#053b38}
.setupbody section.dtab>h2.tabh{color:#05847d}
'''

SETUP_CONTENT_CSS = '''
.card{background:#fff;border:1px solid #e4e7ea;border-radius:12px;padding:16px 18px;margin:14px 0;overflow-x:auto;}
.card h2{font-size:14px;margin:0 0 8px;}
table{border-collapse:collapse;width:100%;font-size:13.5px;}
th,td{text-align:left;padding:7px 9px;border-bottom:1px solid #eceef0;}
th{color:#5f6368;font-size:12px;}
.btn{background:#fff;border:1px solid #dadce0;border-radius:8px;padding:6px 13px;font-size:13.5px;cursor:pointer;color:#1a1d23;font-weight:500;}
.btn.danger{color:#b3261e;}
input[type=text],input[type=password],input[type=number],input[type=email],select{border:1px solid #dadce0;border-radius:8px;padding:6px 10px;font-size:13.5px;}
.pill{display:inline-block;padding:2px 9px;border-radius:11px;font-size:12px;background:#e6f7f5;color:#05847d;}
.pill.adm{background:#ecebf6;color:#4f4a94;}
.areas{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:4px;font-size:13px;}
.note{font-size:13px;color:#80868b;}
label{font-size:13.5px;}
'''


def page(body, msg='', once=None, title=None, sub=None):
    once_html = ''
    if once:
        once_html = (f'<div class="card" style="border-color:#137333">'
                     f'<b data-en="One-time password - copy it now, it is not stored:" '
                     f'data-es="Contraseña de un solo uso - cópiala ahora, no se guarda:">'
                     f'One-time password - copy it now, it is not stored:</b> '
                     f'<code style="font-size:16px">{html.escape(once)}</code></div>')
    msg_html = f'<p class="note">{html.escape(msg)}</p>' if msg else ''
    # Who is signed in, spelled out. Basic auth keeps sending cached
    # credentials, so without this the page you are looking at may
    # belong to a different account than the one you last typed.
    _me = clean_username(request.headers.get('X-Remote-User'))
    _name, _mail, _adm, _lvl = profile_of(_me) if _me else ('', '', 0, '')
    who_html = (
        '<div class="usermenu">'
        '<button class="whoami" onclick="argiaMenu(event)"'
        ' aria-haspopup="true" aria-expanded="false">'
        + html.escape(_name)
        + (f' <span class="wu">({html.escape(_me)})</span>'
           if _name != _me else '')
        + (' <span class="pill adm">admin</span>' if _adm else '')
        + ' <span class="car">▾</span></button>'
        '<div class="umenu" id="umenu">'
        '<a href="/account/" data-en="My account" data-es="Mi cuenta">'
        'My account</a>'
        '<div class="umsep"></div>'
        '<div class="umlabel" data-en="Language" data-es="Idioma">'
        'Language</div>'
        '<div class="umrow">'
        '<button class="lang-btn" data-l="en" onclick="setLang(\'en\')">'
        'EN</button>'
        '<button class="lang-btn" data-l="es" onclick="setLang(\'es\')">'
        'ES</button></div>'
        '<div class="umsep"></div>'
        '<button onclick="argiaLogout()" data-en="Log out"'
        ' data-es="Cerrar sesión">Log out</button>'
        '</div></div>') if _me else ''
    t_en, t_es = title or ('Setup', 'Configuración')
    s_en, s_es = sub or ('Users, plants, finance, CFE and system - one drawer each. '
                         'Changes apply immediately.',
                         'Usuarios, plantas, finanzas, CFE y sistema - un cajón cada uno. '
                         'Los cambios aplican de inmediato.')
    if _portal_host():
        import portal_chrome as PC
        head = (f'<div style="display:flex;flex-direction:column;gap:4px;margin-bottom:6px">'
                f'<div class="kicker">{PC.t("Setup", "Configuración")}</div>'
                f'<h1 class="pt">{PC.t(t_en, t_es)}</h1>'
                f'<div class="muted">{PC.t(s_en, s_es)}</div></div>')
        # v212: the drawer row (.dnav - People/Plants/Finance/CFE/System)
        # IS the folder row above; the anchor chips (.tabbar - the tabs
        # inside one drawer) stay, restyled as quiet portal chips.
        extra = ('<style>' + PC.scoped_css(SETUP_CONTENT_CSS + cat.CATALOG_CSS, '.setupbody')
                 + PC.skin_reset('.setupbody') + SETUP_PORTAL_CSS + _cfe_css() + '</style>')
        me_, is_global_, org_ = actor()
        tabs = None if (is_global_ or org_) else [('cfe', 'CFE & tariffs', 'CFE y tarifas')]
        return PC.page(t_en, head + f'<div class="setupbody">{once_html}{msg_html}{body}</div>',
                       'setup', _portal_drawer(), extra_head=extra, tabs=tabs)
    cfe_css = _cfe_css()
    return f'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex,nofollow"><title>Setup - ARGIA</title>
<style>
body{{margin:0;font-family:"Segoe UI",system-ui,sans-serif;background:#f6f7f8;color:#202124;font-size:15px;}}
.wrap{{max-width:1040px;margin:0 auto;padding:26px 18px 48px;}}
.top{{display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:12px;}}
h1{{font-size:23px;font-weight:700;letter-spacing:.16em;text-transform:uppercase;color:#1c2733;margin:4px 0 0;}}
.logo{{font-size:21px;font-weight:600;letter-spacing:.3em;color:#1c2733;}}
.sub{{color:#5f6368;font-size:13.5px;margin-top:4px;}}
.card{{background:#fff;border:1px solid #e4e7ea;border-radius:10px;padding:16px 18px;margin:14px 0;overflow-x:auto;}}
.card h2{{font-size:14px;margin:0 0 8px;}}
table{{border-collapse:collapse;width:100%;font-size:13.5px;}}
th,td{{text-align:left;padding:7px 9px;border-bottom:1px solid #eceef0;}}
th{{color:#5f6368;font-size:12px;}}
.btn{{background:#fff;border:1px solid #dadce0;border-radius:8px;padding:6px 13px;font-size:13.5px;cursor:pointer;}}
.btn.danger{{color:#b3261e;}}
input[type=text],input[type=password]{{border:1px solid #dadce0;border-radius:8px;padding:6px 10px;font-size:13.5px;}}
.pill{{display:inline-block;padding:2px 9px;border-radius:11px;font-size:12px;background:#e6f4ea;color:#137333;}}
.pill.adm{{background:#ecebf6;color:#4f4a94;}}
.areas{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:4px;font-size:13px;}}
.controls{{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:14px 0;}}
.controls .usermenu{{margin-left:auto;}}
.note{{font-size:13px;color:#80868b;}}
label{{font-size:13.5px;}}
.usermenu{{display:inline-block;position:relative;}}
.whoami{{background:#eef1f4;border:1px solid #dadce0;border-radius:20px;
 padding:5px 12px;font-size:13px;color:#1c2733;font-weight:600;
 cursor:pointer;font-family:inherit;}}
.whoami .wu{{font-weight:400;color:#5f6368;}}
.whoami .car{{margin-left:6px;color:#5f6368;font-size:10px;}}
.umenu{{display:none;position:absolute;right:0;top:calc(100% + 6px);z-index:50;
 min-width:210px;background:#fff;border:1px solid #e4e7ea;border-radius:10px;
 box-shadow:0 6px 24px rgba(0,0,0,.12);padding:6px;text-align:left;}}
.umenu.open{{display:block;}}
.umenu a,.umenu button{{display:block;width:100%;box-sizing:border-box;
 text-align:left;background:none;border:0;border-radius:7px;padding:8px 10px;
 font-size:13.5px;color:#202124;text-decoration:none;cursor:pointer;
 font-family:inherit;}}
.umenu a:hover,.umenu button:hover{{background:#f1f3f5;}}
.umenu .umsep{{border-top:1px solid #e4e7ea;margin:5px 2px;}}
.umenu .umrow{{display:flex;gap:6px;padding:4px 6px 2px;}}
.umenu .umrow button{{border:1px solid #dadce0;text-align:center;padding:5px 0;}}
.umenu .umrow button.active{{border-color:#2a78d6;box-shadow:inset 0 0 0 1px #2a78d6;}}
.umenu .umlabel{{font-size:11px;color:#80868b;padding:6px 10px 0;
 text-transform:uppercase;letter-spacing:.08em;}}
{cat.CATALOG_CSS}
{cfe_css}
</style></head><body><div class="wrap">
<div class="top"><div><h1 data-en="{html.escape(t_en)}" data-es="{html.escape(t_es)}">{html.escape(t_en)}</h1>
<div class="sub" data-en="{html.escape(s_en)}" data-es="{html.escape(s_es)}">{html.escape(s_en)}</div></div>
<img src="{LOGO_URI}" alt="{LOGO_ALT}" style="height:34px;width:auto;margin-top:2px"></div>
<div class="controls"><a class="btn" href="/" data-en="← Reports"
 data-es="← Reportes">← Reports</a><a class="btn" href="/setup/" data-en="Catalog"
 data-es="Catálogo">Catalog</a>{who_html}</div>
{once_html}{msg_html}{body}
<script>
// /logout deletes the session row, then redirects. Plain navigation:
// a pre-flight fetch that returns 401 makes the browser pop its own
// sign-in dialog (reported 2026-08-28).
function argiaLogout(){{location.href='/logout';}}
function argiaMenu(ev){{ev.stopPropagation();
 const m=document.getElementById('umenu');m.classList.toggle('open');}}
document.addEventListener('click',()=>{{
 const m=document.getElementById('umenu');if(m)m.classList.remove('open');}});
document.addEventListener('keydown',e=>{{if(e.key==='Escape'){{
 const m=document.getElementById('umenu');if(m)m.classList.remove('open');}}}});
function setLang(l){{document.querySelectorAll('[data-en]').forEach(e=>{{e.textContent=e.dataset[l]||e.dataset.en;}});
document.querySelectorAll('.lang-btn').forEach(b=>b.classList.toggle('active',b.dataset.l===l));
try{{localStorage.setItem('argia_lang',l);}}catch(e){{}}}}
window.addEventListener('DOMContentLoaded',()=>{{let l='en';
try{{l=localStorage.getItem('argia_lang')||'en';}}catch(e){{}};setLang(l);}});
</script></body></html>'''


def users_table(org=None):
    c = db()
    cols = ('username,level,reports,is_admin,created,disabled,org,'
            'plant_admin,first_name,last_name,email')
    if org:
        rows = c.execute(f'SELECT {cols} '
                         'FROM users WHERE org=? AND is_admin=0 ORDER BY username',
                         (org,)).fetchall()
    else:
        rows = c.execute(f'SELECT {cols} '
                         'FROM users ORDER BY username').fetchall()
    c.close()
    out = ['<div class="card"><h2 data-en="Users" data-es="Usuarios">Users</h2><table>',
           '<tr><th data-en="User" data-es="Usuario">User</th>'
           '<th data-en="Name" data-es="Nombre">Name</th>'
           '<th data-en="Access" data-es="Acceso">Access</th>'
           '<th data-en="Created (UTC)" data-es="Creado (UTC)">Created (UTC)</th><th></th></tr>']
    for (u, level, reports, adm, created, dis, uorg, upadm,
         fname, lname, email) in rows:
        if level == 'argia':
            acc = '<span class="pill">argia - all reports</span>'
        else:
            names = [AREA_LABEL.get(a, a) for a in reports.split(',') if a]
            acc = html.escape(', '.join(names) or ' - ')
        if adm:
            acc += ' <span class="pill adm">admin</span>'
        if upadm and uorg:
            acc += (f' <span class="pill adm">{html.escape(uorg.upper())} '
                    f'<span data-en="company admin" data-es="admin de empresa">company admin</span></span>')
        if dis:
            acc += (' <span class="pill" style="background:#fdeeee;color:#b3261e" '
                    'data-en="suspended" data-es="suspendido">suspended</span>')
        ue = html.escape(u)
        sus_label = ('Enable' if dis else 'Force logout')
        sus_es = ('Reactivar' if dis else 'Forzar salida')
        who = html.escape(display_name(fname, lname, ''))
        mail = html.escape(email or '')
        who_cell = ((f'{who}<br>' if who else '')
                    + (f'<span class="note">{mail}</span>' if mail
                       else ('' if who else '<span class="note"> - </span>')))
        out.append(f'''<tr><td><b>{ue}</b></td><td>{who_cell}</td><td>{acc}</td>
<td>{html.escape(created[:16])}</td><td style="white-space:nowrap">
<a class="btn" href="?edit={ue}" data-en="Edit access" data-es="Editar acceso">Edit access</a>
<form method="post" action="/setup/suspend" style="display:inline">
 <input type="hidden" name="csrf" value="{CSRF}"><input type="hidden" name="username" value="{ue}">
 <button class="btn{'' if dis else ' danger'}" data-en="{sus_label}" data-es="{sus_es}">{sus_label}</button></form>
<form method="post" action="/setup/password" style="display:inline">
 <input type="hidden" name="csrf" value="{CSRF}"><input type="hidden" name="username" value="{ue}">
 <button class="btn" data-en="New password" data-es="Nueva contraseña">New password</button></form>
<form method="post" action="/setup/delete" style="display:inline"
 onsubmit="return confirm('Delete {ue}?')">
 <input type="hidden" name="csrf" value="{CSRF}"><input type="hidden" name="username" value="{ue}">
 <button class="btn danger" data-en="Delete" data-es="Eliminar">Delete</button></form>
</td></tr>''')
    out.append('</table>'
               '<p class="note" data-en="Force logout suspends the account: every open session gets 401 on its next request and the login stops working until you press Enable. With password-based access this is the only real forced logout."'
               ' data-es="Forzar salida suspende la cuenta: toda sesión abierta recibe 401 en su siguiente petición y el acceso queda bloqueado hasta Reactivar. Con acceso por contraseña esta es la única salida forzada real.">'
               'Force logout suspends the account: every open session gets 401 on its next request and the login stops working until you press Enable. With password-based access this is the only real forced logout.</p></div>')
    return ''.join(out)


def add_form(org=None):
    common = f'''<input type="hidden" name="csrf" value="{CSRF}">
<p><input type="text" name="username" placeholder="username or email" required
    pattern="[a-z0-9.@_-]{{2,64}}" title="lowercase letters, digits, . _ - @">
 <input type="password" name="password" placeholder="password (blank = generate)"></p>
<p><input type="text" name="first_name" placeholder="first name" maxlength="60">
 <input type="text" name="last_name" placeholder="surname" maxlength="60">
 <input type="text" name="email" placeholder="email" maxlength="120"></p>
<p class="note" data-en="Usernames are stored lowercase and the login is case-sensitive - the user must type it exactly as listed. Spaces around a pasted password are trimmed."
 data-es="Los usuarios se guardan en minúsculas y el acceso distingue mayúsculas - debe escribirse exactamente como aparece en la lista. Los espacios alrededor de una contraseña pegada se eliminan.">
Usernames are stored lowercase and the login is case-sensitive - the user must type it exactly as listed. Spaces around a pasted password are trimmed.</p>'''
    if org:
        return f'''<div class="card"><h2 data-en="Add user - your company" data-es="Agregar usuario - su empresa">Add user - your company</h2>
<form method="post" action="/setup/add">{common}
<p class="note" data-en="The user will see only the {org.upper()} plant page."
 data-es="El usuario verá solo la página de la planta {org.upper()}.">The user will see only the {org.upper()} plant page.</p>
<p><label><input type="checkbox" name="plant_admin" value="1">
 <span data-en="company admin - can manage your company's users and plant settings"
  data-es="admin de empresa - gestiona usuarios y ajustes de su planta">company admin - can manage your company's users and plant settings</span></label></p>
<p><button class="btn" data-en="Create user" data-es="Crear usuario">Create user</button></p>
</form></div>'''
    boxes = ''.join(
        f'<label><input type="checkbox" name="reports" value="{a}"> {AREA_LABEL[a]}</label>'
        for a in AREAS)
    orgopts = '<option value=""> - </option>' + ''.join(
        f'<option value="{p}">{p.upper()}</option>' for p in PLANTS)
    return f'''<div class="card"><h2 data-en="Add user" data-es="Agregar usuario">Add user</h2>
<form method="post" action="/setup/add">{common}
<p><label><input type="radio" name="level" value="argia">
 <b>argia</b> <span data-en="- employee, access to everything"
  data-es="- empleado, acceso a todo">- employee, access to everything</span></label><br>
<label><input type="radio" name="level" value="custom" checked>
 <b>custom</b> <span data-en="- only the reports checked below"
  data-es="- solo los reportes marcados">- only the reports checked below</span></label></p>
<div class="areas">{boxes}</div>
<p><label data-en="Company (for client users):" data-es="Empresa (para usuarios cliente):">Company (for client users):</label>
 <select name="org" class="btn">{orgopts}</select>
 <label><input type="checkbox" name="plant_admin" value="1">
 <span data-en="company admin - manages that company's users + plant settings"
  data-es="admin de empresa - gestiona usuarios y ajustes de esa planta">company admin - manages that company's users + plant settings</span></label></p>
<p><label><input type="checkbox" name="is_admin" value="1">
 <span data-en="ARGIA admin - full control of everything here"
  data-es="admin ARGIA - control total aquí">ARGIA admin - full control of everything here</span></label></p>
<p><button class="btn" data-en="Create user" data-es="Crear usuario">Create user</button></p>
</form></div>'''


def settings_card(org, is_global):
    """Monthly tariff + expected-production editor (writes to the reporting DB),
    plus investment for payback tracking. org = plant key, lowercase."""
    import datetime as dt
    plant = (request.args.get('plant') or org or 'gto2').lower()
    if plant not in PLANTS or (not is_global and plant != org):
        plant = org
    year = request.args.get('year') or str(dt.date.today().year)
    if not re.fullmatch(r'20\d\d', year):
        year = str(dt.date.today().year)
    try:
        rows = psql(f"SELECT month, coalesce(contract_kwh,0), coalesce(tariff_mxn,0) "
                    f"FROM contract_monthly WHERE plant_key='{plant.upper()}' "
                    f"AND year={int(year)};")
        cur = {int(float(r.split('\t')[0])): (float(r.split('\t')[1]), float(r.split('\t')[2]))
               for r in rows.strip().splitlines() if r.strip()}
        inv = psql(f"SELECT coalesce(investment_mxn,0) FROM plant "
                   f"WHERE plant_key='{plant.upper()}';").strip()
    except RuntimeError as e:
        return f'<div class="card"><p class="note">Settings unavailable: {html.escape(str(e)[:120])}</p></div>'
    sel_p = ''.join(f'<option value="{p}"{" selected" if p == plant else ""}>{p.upper()}</option>'
                    for p in (PLANTS if is_global else [plant]))
    sel_y = ''.join(f'<option value="{y}"{" selected" if str(y) == year else ""}>{y}</option>'
                    for y in range(2024, dt.date.today().year + 3))
    mrows = []
    for m in range(1, 13):
        e, t2 = cur.get(m, (0.0, 0.0))
        mrows.append(
            f'<tr><td>{year}-{m:02d}</td>'
            f'<td class="num"><input type="number" step="any" min="0" name="exp_{m}" '
            f'value="{e if e else ""}" placeholder="kWh" style="width:110px"></td>'
            f'<td class="num"><input type="number" step="any" min="0" name="tar_{m}" '
            f'value="{t2 if t2 else ""}" placeholder="MXN/kWh" style="width:110px"></td></tr>')
    return f'''<div class="card"><h2><span data-en="Plant settings" data-es="Ajustes de planta">Plant settings</span> - {plant.upper()}</h2>
<form method="get" action="." style="display:inline">
 <select name="plant" class="btn" onchange="this.form.submit()">{sel_p}</select>
 <select name="year" class="btn" onchange="this.form.submit()">{sel_y}</select>
</form>
<form method="post" action="/setup/settings">
<input type="hidden" name="csrf" value="{CSRF}">
<input type="hidden" name="plant" value="{plant}">
<input type="hidden" name="year" value="{year}">
<table style="max-width:480px"><tr><th data-en="Month" data-es="Mes">Month</th>
<th class="num" data-en="Expected production, kWh" data-es="Producción esperada, kWh">Expected production, kWh</th>
<th class="num" data-en="Tariff, MXN/kWh" data-es="Tarifa, MXN/kWh">Tariff, MXN/kWh</th></tr>
{''.join(mrows)}</table>
<p><label data-en="Total investment, MXN (for payback tracking):"
 data-es="Inversión total, MXN (para seguimiento de recuperación):">Total investment, MXN (for payback tracking):</label>
 <input type="number" step="any" min="0" name="investment" value="{inv if inv not in ('', '0', '0.00') else ''}"
  placeholder="MXN" style="width:150px"></p>
<p class="note" data-en="Tariff = what your company pays the grid per kWh - production × tariff is shown as savings. Expected production drives the performance indicators and the grey forecast months. Blank fields are left unchanged. Reports regenerate within a minute of saving."
 data-es="Tarifa = lo que su empresa paga a la red por kWh - producción × tarifa se muestra como ahorro. La producción esperada alimenta los indicadores y los meses grises de pronóstico. Campos vacíos no se modifican. Los reportes se regeneran en un minuto.">
Tariff = what your company pays the grid per kWh - production × tariff is shown as savings. Expected production drives the performance indicators and the grey forecast months. Blank fields are left unchanged. Reports regenerate within a minute of saving.</p>
<p><button class="btn" data-en="Save settings" data-es="Guardar ajustes">Save settings</button></p>
</form></div>'''


def edit_form(u):
    me, is_global, org = actor()
    c = db()
    row = c.execute('SELECT level,reports,is_admin,plant_admin,'
                    'first_name,last_name,email FROM users '
                    'WHERE username=?', (u,)).fetchone()
    c.close()
    if not row:
        return ''
    level, reports, adm, upadm, fname, lname, email = row
    who = f'''<p><input type="text" name="first_name" placeholder="first name"
    maxlength="60" value="{html.escape(fname or '')}">
 <input type="text" name="last_name" placeholder="surname"
    maxlength="60" value="{html.escape(lname or '')}">
 <input type="text" name="email" placeholder="email"
    maxlength="120" value="{html.escape(email or '')}"></p>'''
    if not is_global:
        return f'''<div class="card" style="border-color:var(--s1,#2a78d6)">
<h2><span data-en="Edit" data-es="Editar">Edit</span> - {html.escape(u)}</h2>
<form method="post" action="/setup/update">
<input type="hidden" name="csrf" value="{CSRF}">
<input type="hidden" name="username" value="{html.escape(u)}">{who}
<p><label><input type="checkbox" name="plant_admin" value="1"{' checked' if upadm else ''}>
 <span data-en="company admin - can manage your company's users and plant settings"
  data-es="admin de empresa - gestiona usuarios y ajustes de su planta">company admin - can manage your company's users and plant settings</span></label></p>
<p><button class="btn" data-en="Save changes" data-es="Guardar cambios">Save changes</button>
 <a class="btn" href="." data-en="Cancel" data-es="Cancelar">Cancel</a></p>
</form></div>'''
    have = set(reports.split(','))
    boxes = ''.join(
        f'<label><input type="checkbox" name="reports" value="{a}"'
        f'{" checked" if a in have else ""}> {AREA_LABEL[a]}</label>'
        for a in AREAS)
    return f'''<div class="card" style="border-color:var(--s1,#2a78d6)">
<h2><span data-en="Edit access" data-es="Editar acceso">Edit access</span> - {html.escape(u)}</h2>
<form method="post" action="/setup/update">
<input type="hidden" name="csrf" value="{CSRF}">
<input type="hidden" name="username" value="{html.escape(u)}">{who}
<p><label><input type="radio" name="level" value="argia"{' checked' if level == 'argia' else ''}>
 <b>argia</b> <span data-en="- employee, access to everything"
  data-es="- empleado, acceso a todo">- employee, access to everything</span></label><br>
<label><input type="radio" name="level" value="custom"{' checked' if level != 'argia' else ''}>
 <b>custom</b> <span data-en="- only the reports checked below"
  data-es="- solo los reportes marcados">- only the reports checked below</span></label></p>
<div class="areas">{boxes}</div>
<p><label><input type="checkbox" name="plant_admin" value="1"{' checked' if upadm else ''}>
 <span data-en="company admin (of the company set at creation)"
  data-es="admin de empresa (de la empresa asignada al crear)">company admin (of the company set at creation)</span></label><br>
<label><input type="checkbox" name="is_admin" value="1"{' checked' if adm else ''}>
 <span data-en="ARGIA admin - can manage everything here"
  data-es="admin ARGIA - puede gestionar todo aquí">ARGIA admin - can manage everything here</span></label></p>
<p><button class="btn" data-en="Save changes" data-es="Guardar cambios">Save changes</button>
 <a class="btn" href="." data-en="Cancel" data-es="Cancelar">Cancel</a></p>
</form></div>'''


# ---------------------------------------------------------------------------
# Maintenance events - the invoicing maintenance flag (v3 item 11).
# Stored in PostgreSQL (argia_mont.maintenance_event). Fail-closed like the
# sheet tab it replaces: only an APPROVED 'customer' event produces deemed
# (billable) energy at billing time; drafts and argia/force-majeure events
# never invent income. ARGIA admins only.
# ---------------------------------------------------------------------------
MAINT_CATEGORIES = ('customer', 'argia', 'force_majeure', 'cleaning')   # v397: cleaning log (R11), never billed
MAINT_COST_TYPES = ('cleaning', 'repair', 'parts', 'inspection', 'other')
_TS_RE = re.compile(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}$')


def _sqlq(s):
    return "'" + str(s).replace("'", "''") + "'"


def _maint_ensure():
    psql('''CREATE TABLE IF NOT EXISTS maintenance_event (
        id          serial PRIMARY KEY,
        plant_key   text NOT NULL,
        start_ts    timestamptz NOT NULL,
        end_ts      timestamptz,
        category    text NOT NULL DEFAULT 'customer',
        cost_type   text,
        cost_mxn    numeric(12,2),
        note        text,
        approved_by text,
        created_by  text,
        created_at  timestamptz NOT NULL DEFAULT now());''')
    # v342: the compensated kWh agreed for a customer event (shown on the invoice)
    psql('ALTER TABLE maintenance_event ADD COLUMN IF NOT EXISTS deemed_kwh numeric(12,1);')


def maintenance_card():
    try:
        _maint_ensure()
        raw = psql(
            "SELECT id, plant_key,"
            " to_char(start_ts AT TIME ZONE 'America/Mexico_City','YYYY-MM-DD HH24:MI'),"
            " coalesce(to_char(end_ts AT TIME ZONE 'America/Mexico_City','YYYY-MM-DD HH24:MI'),''),"
            " category, coalesce(cost_type,''), coalesce(cost_mxn::text,''),"
            " coalesce(note,''), coalesce(approved_by,''), coalesce(deemed_kwh::text,'')"
            " FROM maintenance_event ORDER BY start_ts DESC LIMIT 40;")
    except RuntimeError as e:
        return ('<div class="card"><p class="note">maintenance events '
                f'unavailable: {html.escape(str(e)[:200])}</p></div>')
    trs = []
    names = plant_names()
    for ln in raw.splitlines():
        r = ln.split('\t')
        if len(r) < 9:
            continue
        mid, pk, st, en, cat, ct, cost, note, appr = r[:9]
        dk = r[9] if len(r) > 9 else ''
        acts = []
        if not en:
            acts.append(
                f'<form method="post" action="/setup/maint/close" style="display:inline">'
                f'<input type="hidden" name="csrf" value="{CSRF}">'
                f'<input type="hidden" name="id" value="{mid}">'
                '<button class="btn" data-en="end now" data-es="terminar">end now</button></form>')
        if not appr:
            acts.append(
                f'<form method="post" action="/setup/maint/approve" style="display:inline">'
                f'<input type="hidden" name="csrf" value="{CSRF}">'
                f'<input type="hidden" name="id" value="{mid}">'
                '<button class="btn" data-en="approve" data-es="aprobar">approve</button></form>')
            acts.append(
                f'<form method="post" action="/setup/maint/delete" style="display:inline">'
                f'<input type="hidden" name="csrf" value="{CSRF}">'
                f'<input type="hidden" name="id" value="{mid}">'
                '<button class="btn" data-en="delete" data-es="borrar">delete</button></form>')
        badge = (f'<span class="pill">approved: {html.escape(appr)}</span>' if appr
                 else '<span class="pill" style="background:#fdf0dc;color:#a05c00">DRAFT - not billable</span>')
        trs.append(
            f'<tr><td>{html.escape(plabel(pk, names))}</td><td>{html.escape(st)}</td>'
            f'<td>{html.escape(en) or "<i>ongoing</i>"}</td>'
            f'<td>{html.escape(cat)}{("<br><b>" + html.escape(dk) + " kWh</b>") if dk else ""}</td>'
            f'<td>{html.escape(ct)}{(" · " + html.escape(cost) + " MXN") if cost else ""}</td>'
            f'<td>{html.escape(note[:40])}</td><td>{badge}</td>'
            f'<td>{"".join(acts)}</td></tr>')
    plant_opts = ''.join(f'<option value="{p}">{html.escape(plabel(p, names))}</option>' for p in PLANTS)
    cat_opts = ''.join(f'<option value="{c}">{c}</option>' for c in MAINT_CATEGORIES)
    ct_opts = '<option value=""></option>' + ''.join(
        f'<option value="{c}">{c}</option>' for c in MAINT_COST_TYPES)
    rows_html = ('<table><tr><th>Plant</th><th data-en="Start MX" data-es="Inicio MX">Start MX</th>'
                 '<th data-en="End MX" data-es="Fin MX">End MX</th><th data-en="Category" data-es="Categoría">Category</th>'
                 '<th data-en="Cost" data-es="Costo">Cost</th><th data-en="Note" data-es="Nota">Note</th>'
                 '<th>Status</th><th></th></tr>' + ''.join(trs) + '</table>'
                 if trs else '<p class="note" data-en="No maintenance events yet." data-es="Sin eventos de mantenimiento.">No maintenance events yet.</p>')
    return f'''<div class="card"><h2 data-en="Maintenance events - the invoicing flag"
 data-es="Eventos de mantenimiento - la bandera de facturación">Maintenance events - the invoicing flag</h2>
<p class="note" data-en="Category 'customer' = customer-caused shutdown: once APPROVED, those hours are billed as deemed energy (contract-anchored), like ARGIA_Solar Invoicing. 'argia', 'force_majeure' and 'cleaning' (module washing - the soiling log measures its gain) are recorded but never billed. Leave End empty for an ongoing event and close it later."
 data-es="Categoría 'customer' = paro causado por el cliente: una vez APROBADO, esas horas se facturan como energía compensada (anclada al contrato). 'argia', 'force_majeure' y 'cleaning' (lavado de módulos - el registro de suciedad mide su ganancia) se registran pero nunca se facturan. Deje Fin vacío para un evento en curso.">
Category 'customer' = customer-caused shutdown: once APPROVED, those hours are billed as deemed energy.</p>
<p><a class="btn" href="/setup/plants/calendar" data-en="Open the PPA calendar - one month per plant, past days included"
 data-es="Abrir el calendario PPA - un mes por planta, días pasados incluidos">Open the PPA calendar - one month per plant, past days included</a></p>
{rows_html}
<form method="post" action="/setup/maint/add" style="margin-top:12px">
<input type="hidden" name="csrf" value="{CSRF}">
<p><select name="plant">{plant_opts}</select>
 <label class="note" data-en="start" data-es="inicio">start</label> <input type="datetime-local" name="start" required>
 <label class="note" data-en="end (optional)" data-es="fin (opcional)">end (optional)</label> <input type="datetime-local" name="end">
 <select name="category">{cat_opts}</select>
 <select name="cost_type">{ct_opts}</select>
 <input name="cost" placeholder="cost MXN" size="9">
 <input name="deemed_kwh" placeholder="compensated kWh (customer)" size="14">
 <input name="note" placeholder="note" size="24">
 <button class="btn" data-en="Log event (draft)" data-es="Registrar evento (borrador)">Log event (draft)</button></p>
</form></div>'''


def _maint_guard():
    me, is_global, org = actor()
    return me if (is_global and check_csrf()) else None


def _post_done(msg, to='/setup/'):
    """Post/Redirect/Get: send the browser back to the main setup page
    with the outcome in ?m=. Returning render() directly leaves the
    browser parked on the POST URL (/setup/mail/add), where every
    relative form action on the page then resolves one level too deep
    and 404s - exactly what bit Tomasz subscribing to a second channel
    (2026-09-02)."""
    from urllib.parse import quote
    path = to.split('#')[0]
    return redirect(path + ('&' if '?' in path else '?') + 'm=' + quote(msg or '')
                    + ('#' + to.split('#')[1] if '#' in to else ''), code=303)


def _maint_back():
    """Where a maintenance form returns: the calendar it came from, else the
    Plants drawer. Only the calendar path is accepted (no open redirect)."""
    b = (request.form.get('back') or '').strip()
    if re.fullmatch(r'/setup/plants/calendar\?plant=[a-z0-9]{2,8}&month=\d{4}-\d{2}', b):
        return b
    return '/setup/plants/#maintenance'


# ---------------------------------------------------------------------------
# v342: the PPA calendar - one month per plant, any day (past included).
# Tomasz 2026-11-02: "some kind of calendar per each ppa plant where I can
# put event like customer maintenance, even in the past, this event will
# show compensated energy for the day instead of actual reading".
# ---------------------------------------------------------------------------
PPA_FALLBACK = ['gto1', 'nl1', 'slp1', 'slp2', 'mex1', 'mex2']
_YM_RE = re.compile(r'^\d{4}-(0[1-9]|1[0-2])$')
WEEKDAYS = (('Mon', 'Lun'), ('Tue', 'Mar'), ('Wed', 'Mié'), ('Thu', 'Jue'), ('Fri', 'Vie'),
            ('Sat', 'Sáb'), ('Sun', 'Dom'))


def _num(v):
    try:
        return float(v) if str(v).strip() != '' else None
    except ValueError:
        return None


def plant_names():
    """{plant_key lower: customer name} from the plant table ("SAG PPA roof
    (CDMX, MEX)" -> "SAG"); {} if unreadable. v343, Tomasz 2026-11-02:
    "the name of customers have to be there not only the codes like MEX1"."""
    try:
        out = {}
        for ln in psql("SELECT lower(plant_key), coalesce(customer,'') FROM plant;").splitlines():
            r = ln.split('\t')
            if len(r) >= 2 and r[1].strip():
                out[r[0].strip()] = short_customer(r[1])
        return out
    except RuntimeError:
        return {}


def short_customer(customer):
    """'HOLIDAY INN EXPRESS, Turistica Arizona PPA roof (SLP, SLP)' ->
    'HOLIDAY INN EXPRESS, Turistica Arizona'. Pure."""
    c = (customer or '').strip()
    for cut in (' PPA', ' CAPEX', ' ('):
        i = c.find(cut)
        if i > 0:
            c = c[:i]
    return c.strip()


def plabel(pk, names):
    """'SAG (MEX1)' - the customer first, the code after; the code alone without a name. Pure."""
    n = (names or {}).get((pk or '').lower())
    return f'{n} ({pk.upper()})' if n else (pk or '').upper()


def ppa_plants():
    """PPA plants = a contract tariff on file; the fixed list if unreadable."""
    try:
        got = sorted({ln.strip().lower() for ln in psql(
            "SELECT DISTINCT plant_key FROM contract_monthly WHERE tariff_mxn IS NOT NULL;").splitlines()
            if ln.strip()})
        got = [p for p in got if p in PLANTS]
        return got or PPA_FALLBACK
    except RuntimeError:
        return PPA_FALLBACK


def calendar_days(ym):
    """[(date, weekday 0=Mon)] of the month. Pure."""
    y, m = int(ym[:4]), int(ym[5:])
    d = _dt.date(y, m, 1)
    out = []
    while d.month == m:
        out.append((d, d.weekday()))
        d += _dt.timedelta(days=1)
    return out


def shift_month(ym, n):
    y, m = int(ym[:4]), int(ym[5:]) + n
    while m < 1:
        y, m = y - 1, m + 12
    while m > 12:
        y, m = y + 1, m - 12
    return '%04d-%02d' % (y, m)


def event_days(start_iso, end_iso, ym):
    """Calendar days of ``ym`` an event touches ('YYYY-MM-DD HH:MM' MX; end ''
    = ongoing, shown to the month end). Pure."""
    s = _dt.datetime.fromisoformat(start_iso)
    last = calendar_days(ym)[-1][0]
    e = _dt.datetime.fromisoformat(end_iso) if end_iso else _dt.datetime(last.year, last.month, last.day, 23, 59)
    out = []
    for d, _w in calendar_days(ym):
        lo = _dt.datetime(d.year, d.month, d.day)
        if s < lo + _dt.timedelta(days=1) and e > lo:
            out.append(d.isoformat())
    return out


def calendar_data(pk, ym):
    first = f'{ym}-01'
    last = calendar_days(ym)[-1][0].isoformat()
    days = {}
    for ln in psql(
            "SELECT d::date, dp.energy_kwh, dp.billable_kwh FROM generate_series("
            f"DATE '{first}', DATE '{last}', interval '1 day') d LEFT JOIN daily_production dp"
            f" ON dp.plant_key = {_sqlq(pk.upper())} AND dp.prod_date = d::date ORDER BY 1;").splitlines():
        r = ln.split('\t')
        if len(r) >= 3:
            days[r[0]] = {'energy': _num(r[1]), 'billable': _num(r[2])}
    try:
        for ln in psql(
                "SELECT prod_date, expected_kwh, lost_kwh, coalesce(expected_basis,'') FROM loss_daily"
                f" WHERE plant_key = {_sqlq(pk.upper())} AND prod_date BETWEEN DATE '{first}' AND DATE '{last}';").splitlines():
            r = ln.split('\t')
            if len(r) >= 4 and r[0] in days:
                days[r[0]].update(expected=_num(r[1]), lost=_num(r[2]), basis=r[3])
    except RuntimeError:
        pass                                   # no loss table here: no estimate, the form stays blank
    events = []
    for ln in psql(
            "SELECT id, to_char(start_ts AT TIME ZONE 'America/Mexico_City','YYYY-MM-DD HH24:MI'),"
            " coalesce(to_char(end_ts AT TIME ZONE 'America/Mexico_City','YYYY-MM-DD HH24:MI'),''),"
            " category, coalesce(deemed_kwh::text,''), coalesce(approved_by,''), coalesce(note,'')"
            f" FROM maintenance_event WHERE plant_key = {_sqlq(pk.upper())}"
            f" AND start_ts < (DATE '{last}' + 1) AT TIME ZONE 'America/Mexico_City'"
            f" AND coalesce(end_ts, now()) >= DATE '{first}' AT TIME ZONE 'America/Mexico_City'"
            " ORDER BY start_ts;").splitlines():
        r = ln.split('\t')
        if len(r) >= 7:
            events.append({'id': r[0], 'start': r[1], 'end': r[2], 'cat': r[3], 'kwh': _num(r[4]),
                           'appr': r[5], 'note': r[6], 'days': event_days(r[1], r[2], ym)})
    reg = None
    for ln in psql("SELECT produced_kwh, coalesce(penalty_kwh,0), amount_mxn FROM invoicing"
                   f" WHERE plant_key = {_sqlq(pk.upper())} AND ref_month = DATE '{first}';").splitlines():
        r = ln.split('\t')
        if len(r) >= 3:
            reg = {'produced': _num(r[0]), 'penalty': _num(r[1]) or 0.0, 'amount': _num(r[2])}
    rule = None
    for ln in psql("SELECT count(contract_kwh), coalesce(sum(contract_kwh),0) FROM contract_monthly"
                   f" WHERE plant_key = {_sqlq(pk.upper())} AND year = {int(ym[:4])};").splitlines():
        r = ln.split('\t')
        if len(r) >= 2:
            rule = contract_rule(int(_num(r[0]) or 0), _num(r[1]), ym)
    return days, events, reg, rule


def contract_rule(months, annual, ym):
    """v344, Tomasz 2026-11-02: compensated kWh per day = annual contracted
    energy / 12 / days in the month. Needs all 12 months of the year. Pure.
    -> {'annual', 'days', 'daily'} or None."""
    if months != 12 or not annual or annual <= 0:
        return None
    nd = len(calendar_days(ym))
    return {'annual': annual, 'days': nd, 'daily': annual / 12.0 / nd}


def daylight_share(start_iso, end_iso, day_iso):
    """Share of the 06:00-20:00 MX daylight window of ``day_iso`` an event
    covers (the engine's daylight_fraction). End '' = to the day's end. Pure."""
    d = _dt.date.fromisoformat(day_iso)
    lo = _dt.datetime(d.year, d.month, d.day, 6)
    hi = _dt.datetime(d.year, d.month, d.day, 20)
    s = max(_dt.datetime.fromisoformat(start_iso), lo)
    e = min(_dt.datetime.fromisoformat(end_iso) if end_iso else hi, hi)
    return max(0.0, min(1.0, (e - s).total_seconds() / 50400.0)) if e > s else 0.0


def event_compensation(e, days, rule):
    """Compensated kWh an APPROVED customer event puts on the month - the
    engine's arithmetic (argia.maintenance.deemed): an agreed figure when
    set, else per day max(0, rule x daylight share - measured x share), the
    full day's measured on a full day. Rounded per day like the nightly
    sync. Pure."""
    if not e.get('appr') or e.get('cat') != 'customer':
        return 0.0
    if e.get('kwh') is not None:
        return e['kwh'] if (e['days'] and e['days'][0] == e['start'][:10]) else 0.0
    if not rule:
        return 0.0
    total = 0.0
    for d in e['days']:
        frac = daylight_share(e['start'], e['end'], d)
        energy = (days.get(d, {}) or {}).get('energy') or 0.0
        comp = rule['daily'] - energy if frac >= 0.999 else rule['daily'] * frac - energy * frac
        total += round(max(0.0, comp), 1)
    return total


def calendar_summary(days, events, reg, rule=None):
    """Month totals and whether the invoice still matches the events. Pure.
    Agreed = Σ compensated kWh of the APPROVED customer events (v344: the
    contract rule unless a figure was agreed)."""
    measured = sum((v.get('energy') or 0.0) for v in days.values())
    on_days = sum(max(0.0, (v.get('billable') or 0.0) - (v.get('energy') or 0.0))
                  for v in days.values() if v.get('billable') is not None)
    agreed = sum(event_compensation(e, days, rule) for e in events)
    out = {'measured': round(measured, 1), 'on_days': round(on_days, 1), 'agreed': round(agreed, 1),
           'invoiced': None, 'reissue': False, 'pending_days': abs(on_days - agreed) > 0.05}
    if reg is not None:
        out['invoiced'] = reg
        out['reissue'] = abs((reg['penalty'] or 0.0) - agreed) > 0.5
    return out


def _fmt(v, nd=1):
    return '-' if v is None else f'{v:,.{nd}f}'


def kwh_cell(e, days, rule, back):
    """Events table: what the event compensates, and a field to change the
    agreed figure (blank = contract rule). A change sends the event back to
    DRAFT - it must be approved again (v344)."""
    if e['cat'] != 'customer':
        return '-'
    shown = (f'{_fmt(e["kwh"])} agreed' if e['kwh'] is not None else
             (f'{_fmt(event_compensation(dict(e, appr="x"), days, rule))} by rule' if rule else 'no rule'))
    return (f'{shown}<form method="post" action="/setup/maint/kwh" style="margin-top:3px">'
            f'<input type="hidden" name="csrf" value="{CSRF}"><input type="hidden" name="id" value="{e["id"]}">'
            f'<input type="hidden" name="back" value="{back}">'
            f'<input name="deemed_kwh" value="{"" if e["kwh"] is None else e["kwh"]}" placeholder="rule" size="7"> '
            '<button class="btn" title="blank = contract rule; the event goes back to DRAFT">change</button></form>')


def calendar_page(pk, ym, day=None, msg=''):
    plants = ppa_plants()
    names = plant_names()
    if pk not in plants:
        pk = plants[0]
    who = html.escape(plabel(pk, names))
    days, events, reg, rule = calendar_data(pk, ym)
    summ = calendar_summary(days, events, reg, rule)
    by_day = {}
    for e in events:
        for d in e['days']:
            by_day.setdefault(d, []).append(e)
    base = f'/setup/plants/calendar?plant={pk}&month={ym}'
    cells = ['<td class="cal-empty"></td>'] * calendar_days(ym)[0][1]
    for d, _w in calendar_days(ym):
        iso = d.isoformat()
        v = days.get(iso, {})
        e_kwh, b_kwh = v.get('energy'), v.get('billable')
        comp = (b_kwh - e_kwh) if (b_kwh is not None and e_kwh is not None and b_kwh > e_kwh + 0.005) else 0.0
        chips = ''.join(
            f'<div class="chip {"c-" + html.escape(e["cat"])}{"" if e["appr"] else " draft"}">#{e["id"]} '
            f'{html.escape(e["cat"])}{(" " + _fmt(e["kwh"]) + " kWh agreed") if e["kwh"] is not None else (" by contract rule" if e["cat"] == "customer" else "")}'
            f'{"" if e["appr"] else " DRAFT"}</div>' for e in by_day.get(iso, []))
        lost = v.get('lost')
        hint = (f'<div class="lost">lost {_fmt(lost)} kWh</div>'
                if (lost and lost > 1 and not by_day.get(iso)) else '')
        add = f'<a class="add" href="{base}&day={d.day}#form" data-en="+ event" data-es="+ evento">+ event</a>'
        sel = ' sel' if (day and d.day == day) else ''
        cells.append(
            f'<td class="cal{sel}"><div class="dn">{d.day}</div>'
            f'<div class="meas">{_fmt(e_kwh)} kWh</div>'
            + (f'<div class="comp">+ {_fmt(comp)} compensated</div>' if comp else '')
            + chips + hint + add + '</td>')
    while len(cells) % 7:
        cells.append('<td class="cal-empty"></td>')
    rows = ''.join('<tr>' + ''.join(cells[i:i + 7]) + '</tr>' for i in range(0, len(cells), 7))
    head = '<tr>' + ''.join(f'<th data-en="{en}" data-es="{es}">{en}</th>' for en, es in WEEKDAYS) + '</tr>'
    tabs = ''.join(f'<a class="ptab{" on" if p == pk else ""}" href="/setup/plants/calendar?plant={p}&month={ym}">'
                   f'{html.escape(plabel(p, names))}</a>' for p in plants)
    nav = (f'<a class="btn" href="/setup/plants/calendar?plant={pk}&month={shift_month(ym, -1)}">&lt;</a> '
           f'<b style="font-size:17px">{who} · {ym}</b> '
           f'<a class="btn" href="/setup/plants/calendar?plant={pk}&month={shift_month(ym, 1)}">&gt;</a>')
    inv = ''
    if summ['invoiced']:
        r = summ['invoiced']
        inv = (f'<p class="note">Invoiced: measured {_fmt(r["produced"])} + compensated {_fmt(r["penalty"])} kWh'
               f' = MXN {_fmt(r["amount"], 2)}</p>')
        if summ['reissue']:
            inv += (f'<p class="warn">The approved customer events of {ym} now total {_fmt(summ["agreed"])} kWh'
                    f' compensated, the invoice has {_fmt(r["penalty"])}. Recalculate the invoices of {ym}.</p>')
        inv += reissue_button(ym, base, summ['reissue'])
        inv += reissue_status(ym)
    elif summ['pending_days']:
        inv = ('<p class="note">Approved events reach the daily table in tonight\'s reconciliation run'
               f' ({_fmt(summ["on_days"])} kWh on the days now, {_fmt(summ["agreed"])} agreed).</p>')
    form = ''
    if day and 1 <= day <= len(calendar_days(ym)):
        iso = f'{ym}-{day:02d}'
        v = days.get(iso, {})
        est = v.get('lost')
        if est is None and v.get('expected') is not None:
            est = max(0.0, v['expected'] - (v.get('energy') or 0.0))
        basis = {'weather': 'irradiance at the site', 'peers': 'the neighbouring plants'}.get(v.get('basis', ''), '')
        cat_opts = ''.join(f'<option value="{c}"{" selected" if c == "customer" else ""}>{c}</option>'
                           for c in MAINT_CATEGORIES)
        rule_txt = (f'Contract rule: {_fmt(rule["annual"], 0)} kWh a year / 12 / {rule["days"]} days = '
                    f'<b>{_fmt(rule["daily"])} kWh</b> for a full day, minus what was measured during the event.'
                    if rule else '<b>No complete contract year on file for this plant</b> - type the agreed kWh.')
        form = f'''<div class="card" id="form"><h2>{who} {iso} - new event</h2>
<p class="note">Measured {_fmt(v.get("energy"))} kWh. {rule_txt} Leave "agreed kWh" empty to apply the contract rule;
 fill it only when a different figure was agreed with the customer. (Platform estimate of the energy lost, for
 reference: {_fmt(est)} kWh{(" from " + basis) if basis else ""}.)</p>
<form method="post" action="/setup/maint/add">
<input type="hidden" name="csrf" value="{CSRF}"><input type="hidden" name="plant" value="{pk}">
<input type="hidden" name="back" value="{base}">
<p>from <input type="datetime-local" name="start" value="{iso}T06:00" required>
 to <input type="datetime-local" name="end" value="{iso}T20:00" required>
 <select name="category">{cat_opts}</select>
 agreed kWh <input name="deemed_kwh" value="" placeholder="contract rule" size="11">
 <input name="note" placeholder="note (what happened, who asked)" size="34">
 <button class="btn">Save as draft</button></p></form></div>'''
    ev_rows = ''.join(
        f'<tr><td>#{e["id"]}</td><td>{html.escape(e["start"])}</td><td>{html.escape(e["end"]) or "<i>ongoing</i>"}</td>'
        f'<td>{html.escape(e["cat"])}</td><td>{kwh_cell(e, days, rule, base)}</td><td>{html.escape(e["note"][:60])}</td>'
        f'<td>{("approved: " + html.escape(e["appr"])) if e["appr"] else "DRAFT"}</td><td>'
        + ('' if e['appr'] else
           f'<form method="post" action="/setup/maint/approve" style="display:inline"><input type="hidden" name="csrf" value="{CSRF}">'
           f'<input type="hidden" name="id" value="{e["id"]}"><input type="hidden" name="back" value="{base}">'
           '<button class="btn">approve</button></form> '
           f'<form method="post" action="/setup/maint/delete" style="display:inline"><input type="hidden" name="csrf" value="{CSRF}">'
           f'<input type="hidden" name="id" value="{e["id"]}"><input type="hidden" name="back" value="{base}">'
           '<button class="btn">delete</button></form>')
        + '</td></tr>' for e in events)
    css = '''<style>.ptab{display:inline-block;padding:5px 11px;margin:0 4px 6px 0;border:1px solid #dadce0;border-radius:8px;
text-decoration:none;color:#3c4043}.ptab.on{background:#05847d;color:#fff;border-color:#05847d}
table.calg{width:100%;table-layout:fixed;border-collapse:collapse}table.calg td{vertical-align:top;border:1px solid #e0e3e7;
height:92px;padding:5px;font-size:12.5px}td.cal-empty{background:#f8f9fa}td.sel{outline:2px solid #05847d}
.dn{font-weight:600}.meas{color:#3c4043}.comp{color:#137333;font-weight:600}.lost{color:#a05c00}
.chip{display:inline-block;margin-top:3px;padding:1px 6px;border-radius:9px;font-size:11.5px;background:#e6f4ea;color:#137333}
.chip.c-argia{background:#e8f0fe;color:#1967d2}.chip.c-force_majeure{background:#fce8e6;color:#c5221f}
.chip.draft{background:#fdf0dc;color:#a05c00}a.add{display:block;margin-top:4px;font-size:11.5px}
p.warn{background:#fce8e6;color:#a50e0e;padding:8px 10px;border-radius:8px}</style>'''
    body = (css + f'''<div class="card"><p>{tabs}</p><p>{nav}</p>
<p class="note">Measured {_fmt(summ["measured"])} kWh · compensated on the days {_fmt(summ["on_days"])} kWh ·
 approved customer events {_fmt(summ["agreed"])} kWh</p>{inv}
<table class="calg">{head}{rows}</table>
<p class="note">Green = compensated energy on the daily table (billable = measured + compensated). Orange "lost" =
 the platform's estimate where nothing was logged. Click "+ event" on any day, past ones included.</p></div>{form}
<div class="card"><h2>{who}: events touching {ym}</h2><table><tr><th>#</th><th>Start MX</th><th>End MX</th><th>Category</th>
<th>Compensated kWh</th><th>Note</th><th>Status</th><th></th></tr>{ev_rows}</table></div>''')
    return page(body, msg=msg, title=('PPA calendar', 'Calendario PPA'),
                sub=('Customer events per plant and day - compensated energy goes on the invoice',
                     'Eventos del cliente por planta y día - la energía compensada va a la factura'))


# ---------------------------------------------------------------------------
# v343: "There should be a button to recalculate invoices" (Tomasz 2026-11-02).
# Two steps, both server-side: a dry run shows every plant's before/after,
# then Apply starts scripts/invoice_reissue.py --apply in the background
# (pi/reissue.sh: daily table, register, annexes, PDFs, Drive, index, then
# every invoice rule). One run at a time (flock); everything is logged.
# ---------------------------------------------------------------------------
REISSUE_SH = os.environ.get('ARGIA_REISSUE_SH', '/root/argia_v2/v2/pi/reissue.sh')
REISSUE_LOG = os.environ.get('ARGIA_REISSUE_LOG', '/root/argia_logs/reissue.log')


def _sh(args, timeout):
    """subprocess seam (tests replace it)."""
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout)


def reissue_button(ym, back, urgent):
    red = ' style="background:#c5221f;color:#fff;border-color:#c5221f"' if urgent else ''
    return (f'<form method="post" action="/setup/plants/calendar/reissue" style="margin:6px 0">'
            f'<input type="hidden" name="csrf" value="{CSRF}"><input type="hidden" name="month" value="{ym}">'
            f'<input type="hidden" name="back" value="{html.escape(back)}">'
            f'<button class="btn"{red}>'
            f'Recalculate the invoices of {ym} (preview first)</button></form>')


def log_block(text, ym):
    """The newest run of ``ym`` in the re-issue log, or ''. Pure."""
    blocks = re.split(r'(?m)^(?==== \d{4}-\d{2}-\d{2} )', text or '')
    mine = [b for b in blocks if b.startswith('=== ') and f' reissue {ym} ' in b.splitlines()[0]]
    return mine[-1].strip() if mine else ''


def reissue_status(ym):
    try:
        with open(REISSUE_LOG, encoding='utf-8', errors='replace') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 60000))
            last = log_block(f.read(), ym)
    except OSError:
        return ''
    if not last:
        return ''
    running = '=== done' not in last
    return (f'<details{" open" if running else ""}><summary class="note">Last recalculation of {ym}'
            f'{" - RUNNING, refresh in a minute" if running else ""}</summary>'
            f'<pre style="white-space:pre-wrap;font-size:12px">{html.escape(last[-6000:])}</pre></details>')


def _ym_or_none(v):
    v = (v or '').strip()
    return v if _YM_RE.match(v) else None


@app.post('/plants/calendar/reissue')
def calendar_reissue_preview():
    me = _maint_guard()
    if not me:
        return stale_page()
    ym = _ym_or_none(request.form.get('month'))
    back = _maint_back()
    if not ym:
        return _post_done(to=back, msg='recalculate: invalid month - nothing done')
    try:
        r = _sh(['bash', REISSUE_SH, ym, 'dry'], timeout=240)
        out = (r.stdout or '') + (r.stderr or '')
    except (OSError, subprocess.TimeoutExpired) as e:
        return _post_done(to=back, msg=f'recalculate: the preview could not run ({e}) - nothing done')
    ok = r.returncode == 0 and 'dry run - nothing written' in out
    apply = (f'''<form method="post" action="/setup/plants/calendar/reissue/apply">
<input type="hidden" name="csrf" value="{CSRF}"><input type="hidden" name="month" value="{ym}">
<input type="hidden" name="back" value="{html.escape(back)}">
<p><label><input type="checkbox" name="confirm" value="yes" required> I checked the figures above: re-issue the
 {ym} invoices (register, annexes, PDFs, Drive)</label></p>
<p><button class="btn" style="background:#05847d;color:#fff;border-color:#05847d">Apply</button>
 <a class="btn" href="{html.escape(back)}">Cancel</a></p></form>''' if ok else
             f'<p class="warn">The preview did not finish cleanly - nothing can be applied. <a href="{html.escape(back)}">Back</a></p>')
    body = (f'<div class="card"><h2>Recalculate the invoices of {ym} - preview (nothing written yet)</h2>'
            f'<p class="note">Every PPA plant of the month: compensated kWh and pesos before and after.'
            f' Plants marked CHANGES get a new register row, annex, PDF and Drive copy.</p>'
            f'<pre style="white-space:pre-wrap;font-size:12.5px">{html.escape(out[-8000:])}</pre>{apply}</div>')
    return page(body, title=('Recalculate invoices', 'Recalcular facturas'), sub=(ym, ym))


@app.post('/plants/calendar/reissue/apply')
def calendar_reissue_apply():
    me = _maint_guard()
    if not me:
        return stale_page()
    ym = _ym_or_none(request.form.get('month'))
    back = _maint_back()
    if not ym or request.form.get('confirm') != 'yes':
        return _post_done(to=back, msg='recalculate: not confirmed - nothing done')
    unit = 'argia-reissue-%s-%d' % (ym.replace('-', ''), int(_time.time()))
    try:
        r = _sh(['systemd-run', '--unit', unit, '--collect', '--setenv', f'ARGIA_ACTOR={me}',
                 '/bin/bash', REISSUE_SH, ym, 'apply'], timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        return _post_done(to=back, msg=f'recalculate: could not start ({e}) - nothing done')
    if r.returncode != 0:
        return _post_done(to=back, msg='recalculate: could not start - ' + (r.stderr or '')[-200:])
    return _post_done(to=back, msg=f'recalculation of {ym} started by {me} - the log is under the invoice line; '
                                   'refresh in a minute')


# ------------------------------------------------------------------ v374: PPA monthly report - publish
PPA_PUBLISH_SH = os.environ.get('ARGIA_PPA_PUBLISH_SH', '/root/argia_v2/v2/pi/ppa_publish.sh')
PPA_STORE = os.environ.get('ARGIA_PPA_REPORT_DIR', '/opt/argia/ppa_report')


def _ppa_published(ym):
    return os.path.exists(os.path.join(PPA_STORE, 'published', ym, 'report.json'))


@app.get('/ppa-report/')
def ppa_report_confirm():
    """The report page's 'Publish this month' (admins only) lands here: one more look, then freeze."""
    me, is_global, _org = actor()
    if not is_global:
        return page('<div class="card"><p>Only ARGIA administrators publish the PPA monthly report.</p></div>')
    ym = _ym_or_none(request.args.get('month'))
    today = (_dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(hours=6)).strftime('%Y-%m')
    if not ym or ym >= today:
        return page('<div class="card"><p>Only a complete month can be published.</p></div>')
    if _ppa_published(ym):
        return page(f'<div class="card"><p>{ym} is already published - a published month never changes. '
                    f'<a href="/ppa-report/{ym}/">Open it</a></p></div>')
    body = (f'<div class="card"><h2>Publish the PPA monthly report of {ym}</h2>'
            f'<p class="note">Publishing freezes the month as the data stands now: the page, both PDFs and the Excel '
            f'keep these numbers for good, even if data arrives later. Check the <a href="/ppa-report/{ym}/" '
            f'target="_blank">draft</a> first.</p>'
            f'<form method="post" action="/setup/ppa-report/publish"><input type="hidden" name="csrf" value="{CSRF}">'
            f'<input type="hidden" name="month" value="{ym}">'
            f'<p><label><input type="checkbox" name="confirm" value="yes" required> I checked the draft of {ym}: publish it '
            f'as {html.escape(me)}</label></p><p><button class="btn">Publish {ym}</button> '
            f'<a class="btn" href="/ppa-report/{ym}/">Cancel</a></p></form></div>')
    return page(body, title=('Publish PPA report', 'Publicar reporte PPA'), sub=(ym, ym))


@app.post('/ppa-report/publish')
def ppa_report_publish():
    me = _maint_guard()
    if not me:
        return stale_page()
    ym = _ym_or_none(request.form.get('month'))
    if not ym or request.form.get('confirm') != 'yes':
        return page('<div class="card"><p>Not confirmed - nothing was published.</p></div>')
    try:
        r = _sh(['bash', PPA_PUBLISH_SH, ym, me], timeout=420)
        out = (r.stdout or '') + (r.stderr or '')
    except (OSError, subprocess.TimeoutExpired) as e:
        return page(f'<div class="card"><p>The publication could not run ({html.escape(str(e))}) - nothing was '
                    f'published.</p></div>')
    if r.returncode == 0 and 'PUBLISHED ' + ym in out:
        return redirect(f'/ppa-report/{ym}/', code=303)
    return page(f'<div class="card"><h2>{ym} was NOT published</h2><pre style="white-space:pre-wrap;font-size:12.5px">'
                f'{html.escape(out[-4000:])}</pre><p><a href="/ppa-report/{ym}/">Back to the report</a></p></div>')


@app.get('/plants/calendar')
def plants_calendar():
    me, is_global, org = actor()
    if not is_global:
        return page('<div class="card"><p>Your account has no management rights.</p></div>')
    pk = (request.args.get('plant') or '').strip().lower()
    ym = (request.args.get('month') or '').strip()
    if not _YM_RE.match(ym):
        ym = (_dt.date.today().replace(day=1) - _dt.timedelta(days=1)).strftime('%Y-%m')
    try:
        day = int(request.args.get('day') or 0)
    except ValueError:
        day = 0
    try:
        _maint_ensure()
    except RuntimeError as e:
        return page(f'<div class="card"><p class="note">calendar unavailable: {html.escape(str(e)[:200])}</p></div>')
    return calendar_page(pk, ym, day or None, msg=(request.args.get('m') or '')[:300])


@app.post('/maint/add')
def maint_add():
    me = _maint_guard()
    if not me:
        return stale_page()
    plant = (request.form.get('plant') or '').strip().lower()
    start = (request.form.get('start') or '').strip()
    end = (request.form.get('end') or '').strip()
    cat = (request.form.get('category') or 'customer').strip()
    ct = (request.form.get('cost_type') or '').strip()
    cost = (request.form.get('cost') or '').strip()
    note = (request.form.get('note') or '').strip()[:200]
    back = _maint_back()
    if plant not in PLANTS or cat not in MAINT_CATEGORIES \
            or not _TS_RE.match(start) or (end and not _TS_RE.match(end)):
        return _post_done(to=back, msg='maintenance: invalid plant/category/time - nothing saved')
    if end and end.replace('T', ' ') <= start.replace('T', ' '):
        return _post_done(to=back, msg='maintenance: the end must be after the start - nothing saved')
    try:
        cost_sql = f'{float(cost):.2f}' if cost else 'NULL'
    except ValueError:
        return _post_done(to=back, msg='maintenance: cost must be a number - nothing saved')
    # v342: an agreed compensated kWh overrides the contract rule (v344)
    dk = (request.form.get('deemed_kwh') or '').strip().replace(',', '')
    try:
        dk_val = float(dk) if dk else None
    except ValueError:
        dk_val = -1.0
    if dk_val is not None and (dk_val < 0 or dk_val != dk_val or dk_val > 1e6):
        return _post_done(to=back, msg='maintenance: compensated kWh must be a number >= 0 - nothing saved')
    # v344: blank = the contract rule (annual / 12 / days in the month)
    dk_sql = f'{dk_val:.1f}' if dk_val is not None else 'NULL'
    mx = "AT TIME ZONE 'America/Mexico_City'"
    end_sql = f"timestamp '{end.replace('T', ' ')}' {mx}" if end else 'NULL'
    ct_sql = _sqlq(ct) if ct in MAINT_COST_TYPES else 'NULL'
    _maint_ensure()
    psql(f"INSERT INTO maintenance_event (plant_key, start_ts, end_ts,"
         f" category, cost_type, cost_mxn, note, created_by, deemed_kwh) VALUES"
         f" ({_sqlq(plant.upper())}, timestamp '{start.replace('T', ' ')}' {mx},"
         f" {end_sql}, {_sqlq(cat)}, {ct_sql}, {cost_sql}, {_sqlq(note)},"
         f" {_sqlq(me)}, {dk_sql});")
    return _post_done(to=back, msg='maintenance event logged as DRAFT - approve it to make it billable')


@app.post('/maint/kwh')
def maint_kwh():
    """v344: change (or clear = contract rule) an event's agreed kWh. The
    event goes back to DRAFT and the change is written into its note."""
    me = _maint_guard()
    if not me:
        return stale_page()
    back = _maint_back()
    try:
        mid = int(request.form.get('id') or 0)
    except ValueError:
        mid = 0
    dk = (request.form.get('deemed_kwh') or '').strip().replace(',', '')
    try:
        val = float(dk) if dk else None
    except ValueError:
        val = -1.0
    if not mid or (val is not None and (val < 0 or val != val or val > 1e6)):
        return _post_done(to=back, msg='maintenance: compensated kWh must be a number >= 0 (or empty for the rule) - nothing changed')
    new_sql = f'{val:.1f}' if val is not None else 'NULL'
    new_txt = f'{val:.1f} kWh agreed' if val is not None else 'contract rule'
    stamp = _dt.datetime.now().strftime('%Y-%m-%d %H:%M')
    psql(f"UPDATE maintenance_event SET deemed_kwh = {new_sql}, approved_by = NULL,"
         f" note = trim(coalesce(note,'') || ' | ' || {_sqlq(stamp + ' ' + me + ': compensated kWh ')}"
         f" || coalesce(deemed_kwh::text || ' kWh', 'contract rule') || ' -> ' || {_sqlq(new_txt)})"
         f" WHERE id = {mid} AND category = 'customer';")
    return _post_done(to=back, msg=f'maintenance event #{mid}: compensated kWh set to {new_txt} - back to DRAFT, approve it again')


@app.post('/maint/close')
def maint_close():
    me = _maint_guard()
    if not me:
        return stale_page()
    try:
        mid = int(request.form.get('id') or 0)
    except ValueError:
        mid = 0
    psql(f'UPDATE maintenance_event SET end_ts = now() WHERE id = {mid} AND end_ts IS NULL;')
    return _post_done(to=_maint_back(), msg=f'maintenance event #{mid} ended now')


@app.post('/maint/approve')
def maint_approve():
    me = _maint_guard()
    if not me:
        return stale_page()
    try:
        mid = int(request.form.get('id') or 0)
    except ValueError:
        mid = 0
    psql(f'UPDATE maintenance_event SET approved_by = {_sqlq(me)} '
         f'WHERE id = {mid} AND approved_by IS NULL;')
    return _post_done(to=_maint_back(), msg=f'maintenance event #{mid} approved - billable if category=customer'
                      ' (on the daily table tonight; an invoiced month needs invoice_reissue)')


@app.post('/maint/delete')
def maint_delete():
    me = _maint_guard()
    if not me:
        return stale_page()
    try:
        mid = int(request.form.get('id') or 0)
    except ValueError:
        mid = 0
    psql(f'DELETE FROM maintenance_event WHERE id = {mid} AND approved_by IS NULL;')
    return _post_done(to=_maint_back(), msg=f'draft maintenance event #{mid} deleted')



# ---------------------------------------------------------------------------
# Email subscriptions (v176) - per-channel mailing lists, admin-managed.
# Channels: maintenance (live alerts, per-plant scopable), financial
# (weekly + monthly report PDF), daily (19:00 PPA performance summary).
# Only PORTAL USERS can subscribe - the form offers accounts with an
# email on file, nothing free-typed. Consumed by alert_mailer,
# financial_mail and daily_perf_mail. This SQL must stay byte-identical
# to argia/alerts/subscriptions.ENSURE_SQL (the bundle cannot import
# the argia package; a unit test compares the two).
# ---------------------------------------------------------------------------
MAIL_CHANNELS = ('maintenance', 'financial', 'daily', 'reports')
MAIL_CHANNEL_LABEL = {
    'maintenance': 'Maintenance - live alerts',
    'financial': 'Financial reports',
    'daily': 'Daily PPA performance (19:00)',
    'reports': 'Daily PDF reports (morning + evening)',
}
MAIL_CHANNEL_LABEL_ES = {   # v237: the people page reads Spanish too
    'maintenance': 'Mantenimiento - alertas en vivo',
    'financial': 'Reportes financieros',
    'daily': 'Desempeño PPA diario (19:00)',
    'reports': 'Reportes PDF diarios (mañana + tarde)',
}


def channel_label(c: str) -> str:
    en = MAIL_CHANNEL_LABEL.get(c, c)
    return (f'<span data-en="{html.escape(en, quote=True)}" data-es="{html.escape(MAIL_CHANNEL_LABEL_ES.get(c, en), quote=True)}">'
            f'{html.escape(en)}</span>')
MAIL_ENSURE_SQL = """CREATE TABLE IF NOT EXISTS mail_subscription (
    email    text NOT NULL,
    channel  text NOT NULL
             CHECK (channel IN ('maintenance','financial','daily','reports')),
    plants   text NOT NULL DEFAULT '',
    enabled  boolean NOT NULL DEFAULT true,
    username text NOT NULL DEFAULT '',
    added_by text,
    added_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (email, channel)
);
ALTER TABLE mail_subscription DROP CONSTRAINT IF EXISTS mail_subscription_channel_check;
ALTER TABLE mail_subscription ADD CONSTRAINT mail_subscription_channel_check
    CHECK (channel IN ('maintenance','financial','daily','reports'));"""


def _mail_ensure():
    psql(MAIL_ENSURE_SQL)


def _mail_users():
    """Portal accounts eligible to receive mail: enabled, email on
    file. [(username, display, email)] - the ONLY source of addresses."""
    c = db()
    rows = c.execute("SELECT username, first_name, last_name, email"
                     " FROM users WHERE disabled=0 AND email != ''"
                     " ORDER BY username").fetchall()
    c.close()
    return [(u, display_name(fn, ln, u), em.strip().lower())
            for u, fn, ln, em in rows if em and em.strip()]


def subscriptions_card():
    try:
        _mail_ensure()
        raw = psql("SELECT email, channel, coalesce(plants,''), enabled,"
                   " coalesce(username,''), coalesce(added_by,'')"
                   " FROM mail_subscription ORDER BY channel, email;")
    except RuntimeError as e:
        return ('<div class="card"><p class="note">subscriptions '
                f'unavailable: {html.escape(str(e)[:200])}</p></div>')
    users = _mail_users()
    by_email = {em: name for _, name, em in users}
    trs = []
    for ln in raw.splitlines():
        r = ln.split('\t')
        if len(r) < 6:
            continue
        email, chan, plants, en, uname, by = r[:6]
        on = en == 't'
        who = by_email.get(email.lower())
        badge = ('<span class="pill" data-en="active" data-es="activa">active</span>' if on else
                 '<span class="pill" style="background:#eceef0;color:#5f6368" data-en="paused" data-es="pausada">paused</span>')
        if who is None:
            badge += (' <span class="pill" style="background:#fdeaea;'
                      'color:#b3261e" data-en="no portal account - not mailed"'
                      ' data-es="sin cuenta - no recibe">no portal account'
                      ' - not mailed</span>')
        scope = (html.escape(plants.replace(',', ', '))
                 if plants.strip() else
                 '<i data-en="all plants" data-es="todas">all plants</i>')
        if chan != 'maintenance':
            scope = ' - '
        acts = (
            f'<form method="post" action="/setup/mail/toggle" style="display:inline">'
            f'<input type="hidden" name="csrf" value="{CSRF}">'
            f'<input type="hidden" name="email" value="{html.escape(email)}">'
            f'<input type="hidden" name="channel" value="{html.escape(chan)}">'
            + ('<button class="btn" data-en="pause" data-es="pausar">pause</button></form>' if on
               else '<button class="btn" data-en="resume" data-es="reanudar">resume</button></form>')
            + f'<form method="post" action="/setup/mail/delete" style="display:inline">'
            f'<input type="hidden" name="csrf" value="{CSRF}">'
            f'<input type="hidden" name="email" value="{html.escape(email)}">'
            f'<input type="hidden" name="channel" value="{html.escape(chan)}">'
            '<button class="btn" data-en="remove" data-es="quitar">remove</button></form>')
        trs.append(
            f'<tr><td><b>{html.escape(who or uname or "?")}</b><br>'
            f'<span class="note">{html.escape(email)}</span></td>'
            f'<td>{channel_label(chan)}</td>'
            f'<td>{scope}</td><td>{badge}</td>'
            f'<td>{html.escape(by)}</td><td>{acts}</td></tr>')
    rows_html = ('<table><tr><th data-en="User" data-es="Usuario">User</th>'
                 '<th data-en="Channel" data-es="Canal">Channel</th>'
                 '<th data-en="Plants" data-es="Plantas">Plants</th>'
                 '<th data-en="Status" data-es="Estado">Status</th>'
                 '<th data-en="Added by" data-es="Agregado por">Added by</th>'
                 '<th></th></tr>' + ''.join(trs) + '</table>'
                 if trs else
                 '<p class="note" data-en="No subscriptions yet - nobody receives any email." data-es="Sin suscripciones - nadie recibe correos.">No subscriptions yet - nobody receives any email.</p>')
    user_opts = ''.join(
        f'<option value="{html.escape(u)}">{html.escape(name)} '
        f'&lt;{html.escape(em)}&gt;</option>' for u, name, em in users)
    chan_opts = ''.join(
        f'<option value="{c}" data-en="{html.escape(MAIL_CHANNEL_LABEL[c], quote=True)}" data-es="{html.escape(MAIL_CHANNEL_LABEL_ES[c], quote=True)}">{html.escape(MAIL_CHANNEL_LABEL[c])}</option>'
        for c in MAIL_CHANNELS)
    plant_boxes = ''.join(
        f'<label style="margin-right:8px;white-space:nowrap">'
        f'<input type="checkbox" name="plants" value="{p.upper()}"> '
        f'{p.upper()}</label>' for p in PLANTS)
    add_form = (
        '<p class="note" data-en="No portal accounts with an email on file - add the email on the user\'s account first." data-es="Ninguna cuenta con correo - agregue el correo en la cuenta primero.">'
        'No portal accounts with an email on file - add the email on the '
        "user's account first.</p>" if not users else f'''
<form method="post" action="/setup/mail/add" style="margin-top:10px">
<input type="hidden" name="csrf" value="{CSRF}">
<p><select name="username">{user_opts}</select>
 <select name="channel">{chan_opts}</select>
 <button class="btn" data-en="Subscribe" data-es="Suscribir">Subscribe</button></p>
<p class="note" data-en="Plant scope - maintenance channel only. Leave all unchecked for ALL plants + server/infrastructure alerts; check specific plants to limit a person to those plants (he then gets no server alerts either)."
 data-es="Alcance por planta - solo canal de mantenimiento. Sin marcar = TODAS las plantas + alertas de servidor; marque plantas para limitar a esa persona (tampoco recibe alertas de servidor).">
Plant scope - maintenance channel only. Unchecked = all plants +
server alerts; checked = only those plants.</p>
<p>{plant_boxes}</p>
</form>''')
    return f'''<div class="card"><h2 data-en="Email subscriptions"
 data-es="Suscripciones de correo">Email subscriptions</h2>
<p class="note" data-en="Three separate lists from service@argia.com.mx: maintenance (live metering/issues, checked every 30 min), financial reports (Friday EOD + month close PDF), daily PPA performance (19:00 MX, preliminary). Only portal users with an email on file can be subscribed."
 data-es="Tres listas desde service@argia.com.mx: mantenimiento (cada 30 min), reportes financieros (viernes EOD + cierre de mes), desempeño diario PPA (19:00 MX). Solo usuarios del portal con correo registrado.">
Three separate lists from service@argia.com.mx: maintenance (live
metering/issues), financial reports (Friday EOD + month close), daily
PPA performance (19:00 MX). Only portal users can be subscribed.</p>
{rows_html}
{add_form}</div>'''


def _mail_channel_ok(chan):
    return chan in MAIL_CHANNELS


@app.post('/mail/add')
def mail_add():
    me = _maint_guard()
    if not me:
        return stale_page()
    uname = (request.form.get('username') or '').strip()
    chan = (request.form.get('channel') or '').strip()
    if not _mail_channel_ok(chan):
        return _post_done(to='/setup/people/#mail', msg='subscriptions: unknown channel - nothing saved')
    match = [(u, n, em) for u, n, em in _mail_users() if u == uname]
    if not match:
        return _post_done(to='/setup/people/#mail', msg='subscriptions: not a portal user with an email'
                      ' on file - nothing saved')
    email = match[0][2]
    plants = ''
    if chan == 'maintenance':
        chosen = [p for p in request.form.getlist('plants')
                  if p.lower() in PLANTS]
        plants = ','.join(sorted({p.upper() for p in chosen}))
    _mail_ensure()
    psql(f"INSERT INTO mail_subscription (email, channel, plants,"
         f" username, added_by) VALUES ({_sqlq(email)}, {_sqlq(chan)},"
         f" {_sqlq(plants)}, {_sqlq(uname)}, {_sqlq(me)})"
         f" ON CONFLICT (email, channel) DO UPDATE SET enabled = true,"
         f" plants = EXCLUDED.plants, username = EXCLUDED.username;")
    scope = plants or 'all plants'
    return _post_done(to='/setup/people/#mail', msg=f'{email} subscribed to {chan} ({scope})')


@app.post('/mail/toggle')
def mail_toggle():
    me = _maint_guard()
    if not me:
        return stale_page()
    email = (request.form.get('email') or '').strip().lower()
    chan = (request.form.get('channel') or '').strip()
    if not _mail_channel_ok(chan):
        return _post_done(to='/setup/people/#mail', msg='subscriptions: unknown channel')
    psql(f'UPDATE mail_subscription SET enabled = NOT enabled'
         f' WHERE email = {_sqlq(email)} AND channel = {_sqlq(chan)};')
    return _post_done(to='/setup/people/#mail', msg=f'{email} / {chan} toggled')


@app.post('/mail/delete')
def mail_delete():
    me = _maint_guard()
    if not me:
        return stale_page()
    email = (request.form.get('email') or '').strip().lower()
    chan = (request.form.get('channel') or '').strip()
    if not _mail_channel_ok(chan):
        return _post_done(to='/setup/people/#mail', msg='subscriptions: unknown channel')
    psql(f'DELETE FROM mail_subscription WHERE email = {_sqlq(email)}'
         f' AND channel = {_sqlq(chan)};')
    return _post_done(to='/setup/people/#mail', msg=f'{email} unsubscribed from {chan}')



# ======================= finance setup (admins) =======================
# /setup/finance - the commercial inputs behind the financial report:
# loans, future installments, FX projections, O&M, LaaS fees, tariffs.
# PG is the single authority (webreport reads it too); every write is
# audited and the report page regenerates immediately.

import finance_core as fin

WEBROOT = os.environ.get('ARGIA_WEBROOT',
                         '/www/hosting/portal.argia.com.mx/www')
REPORT_GEN = os.path.join(sys_dir, 'report_gen.py')


def _fin_month_now():
    """Current MX month 'YYYY-MM' - the first editable month; anything
    earlier is paid history and immutable."""
    import datetime
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(
        ZoneInfo('America/Mexico_City')).strftime('%Y-%m')


def _fin_guard():
    me, is_global, org = actor()
    return me if (is_global and check_csrf()) else None


def _fin_regen():
    """Regenerate the report pages so the edit is visible immediately.
    ~1.2 s measured; a failure must not hide that the DB write already
    happened, so the caller reports it instead of raising."""
    try:
        r = subprocess.run(['/usr/bin/python3', REPORT_GEN, WEBROOT],
                           capture_output=True, text=True, timeout=180)
        return r.returncode == 0
    except Exception:
        return False


def _fin_write(me, plant, loan_id, action, detail, sqls):
    """One audited finance edit: SQL + audit row + report regen.
    Returns the user-facing message."""
    psql(fin.ENSURE_AUDIT_SQL)
    for s in sqls:
        psql(s)
    psql(fin.sql_audit(me, plant, loan_id, action, detail))
    ok = _fin_regen()
    return ('%s - saved; financial report regenerated' % detail if ok else
            '%s - saved, but report regeneration FAILED; it will refresh '
            'on the next scheduled run' % detail)


def _fin_rows(sql):
    return [ln.split('\t') for ln in psql(sql).splitlines() if ln.strip()]


def _fin_fmt(v, dec=2):
    try:
        return f'{float(v):,.{dec}f}'
    except (TypeError, ValueError):
        return ' - '


def finance_sections():
    """The Finance drawer's tabs, each a list of cards (v200 split of the
    old single finance page - same forms, same POST routes)."""
    psql(fin.ENSURE_AUDIT_SQL)
    m0 = _fin_month_now()
    csrf = f'<input type="hidden" name="csrf" value="{CSRF}">'
    mono = 'font-variant-numeric:tabular-nums'
    sect = {k: [] for k, _, _ in cat.drawer('finance')['tabs']}

    # ---- loans ----
    sect['loans'] = [f'''<div class="card"><h2 data-en="How this works"
 data-es="Cómo funciona">How this works</h2>
<p class="note" data-en="Paid history is immutable - every edit applies from the chosen month FORWARD (earliest: {m0}). USD loans: the currency amount and FX are authoritative, MXN is recomputed. Every change is logged below and the financial report regenerates immediately."
 data-es="El historial pagado es inmutable - cada cambio aplica desde el mes elegido EN ADELANTE (mínimo: {m0}). Créditos USD: el monto en divisa y el tipo de cambio mandan, el MXN se recalcula. Todo cambio queda registrado abajo y el reporte financiero se regenera de inmediato.">
Paid history is immutable - edits apply from the chosen month forward.</p></div>''']

    loans = _fin_rows(
        "SELECT l.loan_id, l.plant_key, l.project_name, l.bank,"
        " l.currency, l.principal_mxn, l.total_installments,"
        " to_char(l.first_month,'YYYY-MM'), to_char(l.last_month,'YYYY-MM'),"
        " (SELECT count(*) FROM loan_schedule s WHERE s.loan_id=l.loan_id"
        f"  AND s.ref_month < DATE '{m0}-01'),"
        " (SELECT s.payment_mxn FROM loan_schedule s WHERE s.loan_id=l.loan_id"
        f"  AND s.ref_month >= DATE '{m0}-01' ORDER BY s.ref_month LIMIT 1),"
        " (SELECT s.payment_ccy FROM loan_schedule s WHERE s.loan_id=l.loan_id"
        f"  AND s.ref_month >= DATE '{m0}-01' ORDER BY s.ref_month LIMIT 1),"
        " (SELECT s.xr FROM loan_schedule s WHERE s.loan_id=l.loan_id"
        f"  AND s.ref_month >= DATE '{m0}-01' ORDER BY s.ref_month LIMIT 1)"
        " FROM loan l ORDER BY l.plant_key, l.loan_id;")
    for (lid, pk, name, bank, ccy, principal, total, first, last,
         paid, next_mxn, next_ccy, next_xr) in loans:
        usd = ccy == 'USD'
        e = html.escape
        pay_form = (f'''<form method="post" action="/setup/finance/payments" style="display:inline">
{csrf}<input type="hidden" name="loan_id" value="{e(lid)}">
<label data-en="Payment" data-es="Cuota">Payment</label>
<input type="text" name="amount" size="10" placeholder="{_fin_fmt(next_ccy if usd else next_mxn)}"> {'USD' if usd else 'MXN'}
<label data-en="from" data-es="desde">from</label>
<input type="month" name="from_month" min="{m0}" value="{m0}">
<button class="btn" data-en="Apply" data-es="Aplicar">Apply</button></form>''')
        fx_form = (f'''<form method="post" action="/setup/finance/fx" style="display:inline">
{csrf}<input type="hidden" name="loan_id" value="{e(lid)}">
<label>FX USD/MXN</label>
<input type="text" name="rate" size="7" placeholder="{_fin_fmt(next_xr, 4)}">
<label data-en="from" data-es="desde">from</label>
<input type="month" name="from_month" min="{m0}" value="{m0}">
<button class="btn" data-en="Apply" data-es="Aplicar">Apply</button></form>''') if usd else ''
        principal_form = (f'''<form method="post" action="/setup/finance/principal" style="display:inline">
{csrf}<input type="hidden" name="loan_id" value="{e(lid)}">
<label data-en="Principal MXN" data-es="Principal MXN">Principal MXN</label>
<input type="text" name="amount" size="13" placeholder="{_fin_fmt(principal)}">
<button class="btn" data-en="Apply" data-es="Aplicar">Apply</button></form>''')
        extend_form = (f'''<form method="post" action="/setup/finance/extend" style="display:inline">
{csrf}<input type="hidden" name="loan_id" value="{e(lid)}">
<label data-en="Extend to" data-es="Extender hasta">Extend to</label>
<input type="month" name="to_month" min="{m0}">
<label data-en="at payment" data-es="con cuota">at payment</label>
<input type="text" name="amount" size="10"> {'USD' if usd else 'MXN'}
<button class="btn" data-en="Apply" data-es="Aplicar">Apply</button></form>''')
        trunc_form = (f'''<form method="post" action="/setup/finance/truncate" style="display:inline"
 onsubmit="return confirm('Delete all installments of {e(lid)} from the chosen month onward?')">
{csrf}<input type="hidden" name="loan_id" value="{e(lid)}">
<label data-en="End loan at" data-es="Terminar crédito en">End loan at</label>
<input type="month" name="from_month" min="{m0}">
<button class="btn danger" data-en="Truncate" data-es="Truncar">Truncate</button></form>''')
        sect['loans'].append(f'''<div class="card"><h2>{e(pk)} · {e(lid)} - {e(name)}</h2>
<p class="note" style="{mono}">{e(bank)} · {ccy} ·
<span data-en="principal" data-es="principal">principal</span> {_fin_fmt(principal)} MXN ·
<span data-en="position" data-es="posición">position</span> {paid}/{total} · {first} → {last} ·
<span data-en="next payment" data-es="próxima cuota">next payment</span>
{(_fin_fmt(next_ccy) + ' USD × ' + _fin_fmt(next_xr, 4) + ' = ') if usd and next_ccy else ''}{_fin_fmt(next_mxn)} MXN</p>
<div class="controls">{pay_form}</div>
{f'<div class="controls">{fx_form}</div>' if fx_form else ''}
<div class="controls">{principal_form}</div>
<div class="controls">{extend_form}{trunc_form}</div>
</div>''')

    # ---- O&M per plant ----
    om_rows = []
    for pk, cust, om in _fin_rows(
            "SELECT plant_key, customer, coalesce(om_cost_monthly_mxn,0)"
            " FROM plant WHERE active ORDER BY plant_key;"):
        om_rows.append(f'''<tr><td>{html.escape(pk)}</td>
<td>{html.escape(cust)}</td><td style="{mono}">{_fin_fmt(om)}</td>
<td><form method="post" action="/setup/finance/om">{csrf}
<input type="hidden" name="plant" value="{html.escape(pk)}">
<input type="text" name="amount" size="9">
<button class="btn" data-en="Set" data-es="Fijar">Set</button></form></td></tr>''')
    sect['om'].append('<div class="card"><h2 data-en="O&amp;M - monthly cost (MXN)"'
                 ' data-es="O&amp;M - costo mensual (MXN)">O&amp;M - monthly'
                 ' cost (MXN)</h2><table><tr><th>Plant</th><th>Customer</th>'
                 '<th data-en="Current" data-es="Actual">Current</th>'
                 '<th data-en="New value" data-es="Nuevo valor">New value</th>'
                 '</tr>' + ''.join(om_rows) + '</table>'
                 # v424: since v423 the financial report carries no O&M (Tomasz, 23 Dec 2026: "added manually
                 # without any math behind") - say so where the value is set, so nobody expects it to count
                 '<p class="note" data-en="Not used by the financial report since v423 (23 Dec 2026): revenue and'
                 ' bank debt service only. Kept for reference." data-es="No se usa en el reporte financiero desde'
                 ' v423 (23 dic 2026): solo ingreso y servicio de deuda bancario. Se conserva como referencia.">'
                 'Not used by the financial report since v423 (23 Dec 2026): revenue and bank debt service only.'
                 ' Kept for reference.</p></div>')

    # ---- LaaS fees + PPA tariffs (contract_monthly, future months) ----
    fee_rows = []
    for pk, fee in _fin_rows(
            "SELECT plant_key, fixed_income_ccy FROM contract_monthly"
            f" WHERE make_date(year, month, 1) = DATE '{m0}-01'"
            " AND fixed_income_ccy IS NOT NULL ORDER BY plant_key;"):
        fee_rows.append(f'''<tr><td>{html.escape(pk)}</td>
<td style="{mono}">{_fin_fmt(fee)} USD</td>
<td><form method="post" action="/setup/finance/fee">{csrf}
<input type="hidden" name="plant" value="{html.escape(pk)}">
<input type="text" name="amount" size="9">
<label data-en="from" data-es="desde">from</label>
<input type="month" name="from_month" min="{m0}" value="{m0}">
<button class="btn" data-en="Set" data-es="Fijar">Set</button></form></td></tr>''')
    tariff_rows = []
    for pk, tar in _fin_rows(
            "SELECT plant_key, tariff_mxn FROM contract_monthly"
            f" WHERE make_date(year, month, 1) = DATE '{m0}-01'"
            " AND tariff_mxn IS NOT NULL ORDER BY plant_key;"):
        tariff_rows.append(f'''<tr><td>{html.escape(pk)}</td>
<td style="{mono}">{_fin_fmt(tar, 4)} MXN/kWh</td>
<td><form method="post" action="/setup/finance/tariff">{csrf}
<input type="hidden" name="plant" value="{html.escape(pk)}">
<input type="text" name="amount" size="8">
<label data-en="from" data-es="desde">from</label>
<input type="month" name="from_month" min="{m0}" value="{m0}">
<button class="btn" data-en="Set" data-es="Fijar">Set</button></form></td></tr>''')
    sect['fees'].append('<div class="card"><h2 data-en="LaaS monthly fees (native'
                 ' currency)" data-es="Cuotas LaaS (moneda nativa)">LaaS'
                 ' monthly fees (native currency)</h2><table><tr><th>Asset'
                 '</th><th data-en="Current month" data-es="Mes actual">'
                 'Current month</th><th data-en="New value (flat, from month)"'
                 ' data-es="Nuevo valor (fijo, desde mes)">New value (flat,'
                 ' from month)</th></tr>' + ''.join(fee_rows) +
                 '</table></div>')
    sect['tariffs'].append('<div class="card"><h2 data-en="PPA tariffs (MXN/kWh)"'
                 ' data-es="Tarifas PPA (MXN/kWh)">PPA tariffs (MXN/kWh)</h2>'
                 '<p class="note" data-en="Sets a FLAT tariff from the chosen'
                 ' month onward - contract escalations after that month are'
                 ' overwritten. Use only for renegotiations."'
                 ' data-es="Fija una tarifa PLANA desde el mes elegido -'
                 ' las escalaciones contractuales posteriores se'
                 ' sobrescriben. Solo para renegociaciones.">Sets a FLAT'
                 ' tariff from the chosen month onward.</p><table><tr>'
                 '<th>Plant</th><th data-en="Current month"'
                 ' data-es="Mes actual">Current month</th>'
                 '<th data-en="New value (flat, from month)"'
                 ' data-es="Nuevo valor (fijo, desde mes)">New value</th>'
                 '</tr>' + ''.join(tariff_rows) + '</table></div>')

    # ---- performance settings per plant (management asks, 2026-09-02) ----
    psql(fin.ENSURE_SLA_COL_SQL)
    pr_rows = []
    for pk, cust, prb, sla, pf in _fin_rows(
            "SELECT plant_key, customer, coalesce(pr_baseline,0),"
            " coalesce(sla_target,0), portfolio"
            " FROM plant WHERE active ORDER BY portfolio, plant_key;"):
        cur = f'{float(prb)*100:.1f}%' if prb not in ('', '0') else ' - '
        sla_cur = (f'{float(sla)*100:.1f}%' if sla not in ('', '0')
                   else '98% <span class="note" data-en="(assumed)"'
                        ' data-es="(supuesto)">(assumed)</span>')
        pr_rows.append(f'''<tr><td>{html.escape(pk)}</td>
<td>{html.escape(cust)}</td><td>{html.escape(pf or "")}</td>
<td style="{mono}">{cur}</td>
<td><form method="post" action="/setup/finance/prbaseline">{csrf}
<input type="hidden" name="plant" value="{html.escape(pk)}">
<input type="text" name="value" size="6" placeholder="0.85">
<button class="btn" data-en="Set" data-es="Fijar">Set</button></form></td>
<td style="{mono}">{sla_cur}</td>
<td><form method="post" action="/setup/finance/sla">{csrf}
<input type="hidden" name="plant" value="{html.escape(pk)}">
<input type="text" name="value" size="6" placeholder="0.98">
<button class="btn" data-en="Set" data-es="Fijar">Set</button></form></td></tr>''')
    sect['baselines'].append('<div class="card"><h2 data-en="Performance - PR baseline'
                 ' &amp; availability SLA per plant" data-es="Desempeño -'
                 ' línea base de PR y SLA de disponibilidad por planta">'
                 'Performance - PR baseline &amp; availability SLA per'
                 ' plant</h2>'
                 '<p class="note" data-en="PR baseline: clean-state'
                 ' Performance Ratio reference (0.50–1.00, e.g. 0.85) -'
                 ' sets the PR tile color and the soiling-drift line. SLA:'
                 ' per-contract availability target (0.80–1.00); until one'
                 ' is set the pages use 98% labeled as assumed. This editor'
                 ' is the authority; changes are audited and pages'
                 ' regenerate immediately." data-es="Línea base de PR:'
                 ' referencia en estado limpio (0.50–1.00, ej. 0.85) -'
                 ' define el color del PR y la deriva por suciedad. SLA:'
                 ' objetivo contractual de disponibilidad (0.80–1.00);'
                 ' mientras no se fije, las páginas usan 98% marcado como'
                 ' supuesto. Este editor es la autoridad; los cambios quedan'
                 ' auditados y las páginas se regeneran de inmediato.">'
                 'PR baseline and availability SLA per plant.</p>'
                 '<table><tr><th>Plant</th><th>Customer</th><th>Type</th>'
                 '<th data-en="PR baseline" data-es="Línea base PR">PR'
                 ' baseline</th><th data-en="New PR" data-es="Nuevo PR">New'
                 ' PR</th><th>SLA</th><th data-en="New SLA" data-es="Nuevo'
                 ' SLA">New SLA</th></tr>'
                 + ''.join(pr_rows) + '</table></div>')

    # ---- audit tail ----
    audit = _fin_rows(
        "SELECT to_char(ts AT TIME ZONE 'America/Mexico_City',"
        " 'YYYY-MM-DD HH24:MI'), username, plant_key, loan_id, detail"
        " FROM finance_audit ORDER BY id DESC LIMIT 15;")
    audit_rows = ''.join(
        f'<tr><td style="{mono}">{html.escape(a[0])}</td>'
        f'<td>{html.escape(a[1])}</td><td>{html.escape(a[2] or a[3])}</td>'
        f'<td>{html.escape(a[4])}</td></tr>'
        for a in audit if len(a) >= 5)
    sect['changelog'].append('<div class="card"><h2 data-en="Change log (last 15)"'
                 ' data-es="Registro de cambios (últimos 15)">Change log'
                 ' (last 15)</h2><table><tr><th data-en="When (MX)"'
                 ' data-es="Cuándo (MX)">When (MX)</th><th data-en="Who"'
                 ' data-es="Quién">Who</th><th>Asset</th><th data-en="What"'
                 ' data-es="Qué">What</th></tr>' + (
                     audit_rows or '<tr><td colspan="4" class="note"'
                     ' data-en="No changes yet." data-es="Sin cambios aún.">'
                     'No changes yet.</td></tr>') + '</table></div>')

    sect['invoicing'].append(invoicing_card())
    return sect


def invoicing_card():
    """Read-only: the invoicing register (what was actually billed).
    Where new invoiced months get entered is an open decision (v192)."""
    mono = 'font-variant-numeric:tabular-nums'
    rows = _fin_rows(
        "SELECT to_char(ref_month,'YYYY-MM'), plant_key,"
        " coalesce(produced_kwh::text,''), coalesce(penalty_kwh::text,''),"
        " coalesce(billable_kwh::text,''), coalesce(amount_mxn::text,''),"
        " check_status, coalesce(source,'')"
        " FROM invoicing WHERE produced_kwh IS NOT NULL"
        " ORDER BY ref_month DESC, plant_key LIMIT 36;")
    trs = ''.join(
        f'<tr><td style="{mono}">{html.escape(r[0])}</td><td>{html.escape(r[1])}</td>'
        f'<td style="{mono}">{_fin_fmt(r[2], 1)}</td><td style="{mono}">{_fin_fmt(r[3], 1)}</td>'
        f'<td style="{mono}">{_fin_fmt(r[4], 1)}</td><td style="{mono}">{_fin_fmt(r[5])}</td>'
        f'<td>{html.escape(r[6])}</td><td class="note">{html.escape(r[7])}</td></tr>'
        for r in rows if len(r) >= 8)
    return ('<div class="card"><h2 data-en="Invoicing register (last 36 plant-months)"'
            ' data-es="Registro de facturación (últimos 36 planta-mes)">'
            'Invoicing register (last 36 plant-months)</h2>'
            '<p class="note" data-en="What was actually invoiced per plant-month - the annex'
            ' renders invoiced months from here. Read-only: the entry form for new months is'
            ' pending a decision (admin card vs. the reconciliation close)."'
            ' data-es="Lo facturado por planta-mes - el anexo muestra los meses facturados'
            ' desde aquí. Solo lectura: el formulario para meses nuevos espera una decisión.">'
            'What was actually invoiced per plant-month.</p>'
            '<table><tr><th>Month</th><th>Plant</th><th>Produced kWh</th><th>Penalty kWh</th>'
            '<th>Billable kWh</th><th>Amount MXN</th><th>Check</th><th>Source</th></tr>'
            + (trs or '<tr><td colspan="8" class="note">No invoiced months yet.</td></tr>')
            + '</table></div>')


def finance_page(msg=''):
    """The Finance drawer (v200). Kept as the name every finance POST
    handler returns, so the edit outcome lands on the drawer."""
    me, is_global, org = actor()
    if not is_global:
        return page('<div class="card"><p data-en="Admins only." '
                    'data-es="Solo administradores.">Admins only.</p>'
                    '</div>', msg=msg)
    d = cat.drawer('finance')
    sect = finance_sections()
    body = cat.drawer_page(d, [(k, ''.join(v)) for k, v in sect.items()])
    return page(body, msg=msg, title=('Finance', 'Finanzas'),
                sub=(d['sub_en'], d['sub_es']))


def _fin_loan(loan_id):
    """(plant_key, currency, last_month 'YYYY-MM', last_no) or None."""
    r = _fin_rows(
        "SELECT l.plant_key, l.currency, to_char(max(s.ref_month),'YYYY-MM'),"
        " max(s.installment_no) FROM loan l LEFT JOIN loan_schedule s"
        f" ON s.loan_id = l.loan_id WHERE l.loan_id = {_sqlq(loan_id)}"
        " GROUP BY 1, 2;")
    return r[0] if r and len(r[0]) >= 4 else None


@app.get('/finance')
def finance():
    return finance_page()


@app.post('/finance/om')
def finance_om():
    me = _fin_guard()
    if not me:
        return stale_page()
    plant = (request.form.get('plant') or '').strip().upper()
    amount = fin.parse_num(request.form.get('amount'), 0, fin.MAX_OM)
    if plant.lower() not in PLANTS + ['loax1', 'lgto1'] or amount is None:
        return finance_page(msg='O&M: invalid plant or amount - nothing saved')
    return finance_page(msg=_fin_write(
        me, plant, '', 'om',
        f'{plant}: O&M set to {amount:,.2f} MXN/month',
        [fin.sql_set_om(plant, amount)]))


@app.post('/finance/prbaseline')
def finance_prbaseline():
    me = _fin_guard()
    if not me:
        return stale_page()
    plant = (request.form.get('plant') or '').strip().upper()
    value = fin.parse_num(request.form.get('value'), fin.PRB_MIN,
                          fin.PRB_MAX)
    known = [r[0] for r in _fin_rows(
        "SELECT plant_key FROM plant WHERE active;")]
    if plant not in known or value is None:
        return finance_page(msg='PR baseline: invalid plant or value '
                                '(0.50–1.00) - nothing saved')
    return finance_page(msg=_fin_write(
        me, plant, '', 'pr_baseline',
        f'{plant}: PR baseline set to {value*100:.1f}%',
        [fin.sql_set_pr_baseline(plant, value)]))


@app.post('/finance/sla')
def finance_sla():
    me = _fin_guard()
    if not me:
        return stale_page()
    plant = (request.form.get('plant') or '').strip().upper()
    value = fin.parse_num(request.form.get('value'), fin.SLA_MIN,
                          fin.SLA_MAX)
    known = [r[0] for r in _fin_rows(
        "SELECT plant_key FROM plant WHERE active;")]
    if plant not in known or value is None:
        return finance_page(msg='SLA: invalid plant or value '
                                '(0.80–1.00) - nothing saved')
    psql(fin.ENSURE_SLA_COL_SQL)
    return finance_page(msg=_fin_write(
        me, plant, '', 'sla_target',
        f'{plant}: availability SLA set to {value*100:.1f}%',
        [fin.sql_set_sla(plant, value)]))


@app.post('/finance/principal')
def finance_principal():
    me = _fin_guard()
    if not me:
        return stale_page()
    lid = (request.form.get('loan_id') or '').strip()
    info = _fin_loan(lid)
    amount = fin.parse_num(request.form.get('amount'), 1, fin.MAX_PRINCIPAL)
    if not info or amount is None:
        return finance_page(msg='principal: invalid loan or amount - nothing saved')
    return finance_page(msg=_fin_write(
        me, info[0], lid, 'principal',
        f'{lid}: principal set to {amount:,.2f} MXN',
        [fin.sql_set_principal(lid, amount)]))


@app.post('/finance/payments')
def finance_payments():
    me = _fin_guard()
    if not me:
        return stale_page()
    lid = (request.form.get('loan_id') or '').strip()
    info = _fin_loan(lid)
    from_ym = fin.parse_month(request.form.get('from_month'),
                              min_month=_fin_month_now())
    if not info or not from_ym:
        return finance_page(msg='payments: invalid loan or month - nothing saved')
    usd = info[1] == 'USD'
    amount = fin.parse_num(request.form.get('amount'), 0,
                           fin.MAX_PAYMENT_CCY if usd else fin.MAX_PAYMENT_MXN)
    if amount is None:
        return finance_page(msg='payments: invalid amount - nothing saved')
    sql = (fin.sql_set_payment_ccy(lid, from_ym, amount) if usd
           else fin.sql_set_payment_mxn(lid, from_ym, amount))
    return finance_page(msg=_fin_write(
        me, info[0], lid, 'payments',
        f'{lid}: payment {amount:,.2f} {"USD" if usd else "MXN"} from {from_ym}',
        [sql]))


@app.post('/finance/fx')
def finance_fx():
    me = _fin_guard()
    if not me:
        return stale_page()
    lid = (request.form.get('loan_id') or '').strip()
    info = _fin_loan(lid)
    from_ym = fin.parse_month(request.form.get('from_month'),
                              min_month=_fin_month_now())
    rate = fin.parse_num(request.form.get('rate'), fin.FX_MIN, fin.FX_MAX)
    if not info or info[1] != 'USD' or not from_ym or rate is None:
        return finance_page(msg='FX: invalid loan/month/rate - nothing saved')
    return finance_page(msg=_fin_write(
        me, info[0], lid, 'fx',
        f'{lid}: FX projection {rate:.4f} USD/MXN from {from_ym}',
        [fin.sql_set_fx(lid, from_ym, rate)]))


@app.post('/finance/extend')
def finance_extend():
    me = _fin_guard()
    if not me:
        return stale_page()
    lid = (request.form.get('loan_id') or '').strip()
    info = _fin_loan(lid)
    to_ym = fin.parse_month(request.form.get('to_month'),
                            min_month=_fin_month_now())
    if not info or not to_ym:
        return finance_page(msg='extend: invalid loan or month - nothing saved')
    pk, ccy, last_ym, last_no = info[0], info[1], info[2], int(info[3] or 0)
    usd = ccy == 'USD'
    amount = fin.parse_num(request.form.get('amount'), 0,
                           fin.MAX_PAYMENT_CCY if usd else fin.MAX_PAYMENT_MXN)
    if amount is None:
        return finance_page(msg='extend: invalid amount - nothing saved')
    months = fin.months_seq(last_ym, to_ym)
    if not months:
        return finance_page(msg=f'extend: {lid} already runs through {last_ym} - nothing to add')
    xr = None
    if usd:
        r = _fin_rows("SELECT xr FROM loan_schedule WHERE loan_id ="
                      f" {_sqlq(lid)} AND xr IS NOT NULL"
                      " ORDER BY ref_month DESC LIMIT 1;")
        xr = float(r[0][0]) if r and r[0][0] else 17.98
    sqls = [fin.sql_extend(lid, last_no + 1, months, amount,
                           payment_ccy=amount if usd else None,
                           xr=xr if usd else None),
            fin.sql_loan_span_refresh(lid)]
    return finance_page(msg=_fin_write(
        me, pk, lid, 'extend',
        f'{lid}: extended {len(months)} month(s) to {to_ym} at '
        f'{amount:,.2f} {"USD" if usd else "MXN"}', sqls))


@app.post('/finance/truncate')
def finance_truncate():
    me = _fin_guard()
    if not me:
        return stale_page()
    lid = (request.form.get('loan_id') or '').strip()
    info = _fin_loan(lid)
    from_ym = fin.parse_month(request.form.get('from_month'),
                              min_month=_fin_month_now())
    if not info or not from_ym:
        return finance_page(msg='truncate: invalid loan or month - nothing saved')
    return finance_page(msg=_fin_write(
        me, info[0], lid, 'truncate',
        f'{lid}: installments from {from_ym} onward removed',
        fin.sql_truncate(lid, from_ym)))


@app.post('/finance/fee')
def finance_fee():
    me = _fin_guard()
    if not me:
        return stale_page()
    plant = (request.form.get('plant') or '').strip().upper()
    from_ym = fin.parse_month(request.form.get('from_month'),
                              min_month=_fin_month_now())
    amount = fin.parse_num(request.form.get('amount'), 0, fin.MAX_FEE_CCY)
    if not re.match(r'^[A-Z0-9]{3,6}$', plant) or not from_ym \
            or amount is None:
        return finance_page(msg='fee: invalid asset/month/amount - nothing saved')
    return finance_page(msg=_fin_write(
        me, plant, '', 'fee',
        f'{plant}: LaaS fee {amount:,.2f} (native ccy) from {from_ym}',
        [fin.sql_set_fee(plant, from_ym, amount)]))


@app.post('/finance/tariff')
def finance_tariff():
    me = _fin_guard()
    if not me:
        return stale_page()
    plant = (request.form.get('plant') or '').strip().upper()
    from_ym = fin.parse_month(request.form.get('from_month'),
                              min_month=_fin_month_now())
    amount = fin.parse_num(request.form.get('amount'), 0.01, fin.MAX_TARIFF)
    if plant.lower() not in PLANTS or not from_ym or amount is None:
        return finance_page(msg='tariff: invalid plant/month/amount - nothing saved')
    return finance_page(msg=_fin_write(
        me, plant, '', 'tariff',
        f'{plant}: tariff {amount:.4f} MXN/kWh (flat) from {from_ym}',
        [fin.sql_set_tariff(plant, from_ym, amount)]))


# =============================================================== v200: the catalog
# One colour-coded drawer per domain, tabs inside, one card per subject.
# The pure parts (model, nav, parsers) live in setup_catalog.py; the
# cards below are the existing ones moved under drawers plus read-only
# views over PostgreSQL / systemd. Company admins (org users) keep the
# old single page: their world is their users only.

def _env_switches():
    try:
        with open(ENV_FILE, encoding='utf-8') as fh:
            return cat.parse_env_switches(fh.read())
    except OSError:
        return {}


ENV_FILE = os.environ.get('ARGIA_ENV_FILE', '/root/.argia_env')
BACKUP_DIR = os.environ.get('ARGIA_BACKUP_DIR', '/root/argia_backups')
ASK_ALLOW = os.path.join(AUTH_DIR, 'ask_allow.txt')


def _rows(sql):
    try:
        return _fin_rows(sql)
    except RuntimeError as e:
        return [['__error__', str(e)[:160]]]


def _table(headers, rows, empty=' - '):
    if rows and rows[0] and rows[0][0] == '__error__':
        return f'<p class="note">unavailable: {html.escape(rows[0][1])}</p>'
    th = ''.join(f'<th>{html.escape(h)}</th>' for h in headers)
    trs = ''.join('<tr>' + ''.join(f'<td>{html.escape(str(c))}</td>' for c in r) + '</tr>'
                  for r in rows)
    return (f'<table><tr>{th}</tr>{trs or f"<tr><td colspan={len(headers)} class=note>{empty}</td></tr>"}'
            '</table>')


def plants_list_card():
    rows = _rows("SELECT plant_key, customer, brand, coalesce(kwp_dc::text,''),"
                 " coalesce(kwp_ac::text,''), coalesce(portfolio,''),"
                 " CASE WHEN active THEN 'yes' ELSE 'no' END,"
                 " coalesce(pr_baseline::text,''), coalesce(installation_date::text,''),"
                 " coalesce(client_channel,'') FROM plant ORDER BY portfolio, plant_key;")
    return ('<div class="card"><h2 data-en="Plants (PostgreSQL plant table)"'
            ' data-es="Plantas (tabla plant)">Plants</h2>'
            '<p class="note" data-en="The configuration every job runs on since v198. Read-only'
            ' here; the per-plant edit card (all 42 fields, add / deactivate) is the next step of'
            ' the catalog. Expectations and tariffs: the tab below; PR baseline and O&amp;M: Finance."'
            ' data-es="La configuración con la que corren todos los trabajos desde v198. Solo lectura;'
            ' la ficha editable por planta es el siguiente paso.">'
            'The configuration every job runs on.</p>'
            + _table(['Plant', 'Customer', 'Brand', 'kWp DC', 'kW AC', 'Portfolio', 'Active',
                      'PR baseline', 'Installed', 'Client channel'], rows) + '</div>')


def inverters_list_card():
    rows = _rows("SELECT plant_key, inverter_sn, coalesce(inverter_label,''),"
                 " coalesce(rated_kw::text,''), coalesce(rated_kw_dc,''), coalesce(phase,''),"
                 " coalesce(date_producing::text,''), coalesce(date_decommissioned::text,''),"
                 " CASE WHEN active THEN 'yes' ELSE 'no' END FROM inverter"
                 " ORDER BY plant_key, inverter_label, inverter_sn;")
    return ('<div class="card"><h2 data-en="Inverters (PostgreSQL inverter table)"'
            ' data-es="Inversores (tabla inverter)">Inverters</h2>'
            + _table(['Plant', 'Serial', 'Label', 'kW AC', 'kW DC', 'Phase', 'Producing since',
                      'Decommissioned', 'Active'], rows) + '</div>')


def ask_allow_card():
    try:
        with open(ASK_ALLOW, encoding='utf-8') as fh:
            names = [ln.strip() for ln in fh if ln.strip() and not ln.startswith('#')]
    except OSError:
        names = None
    body = ('<p class="note">allow-list file not found</p>' if names is None else
            ('<ul>' + ''.join(f'<li>{html.escape(n)}</li>' for n in names) + '</ul>'
             if names else '<p class="note">empty - nobody can use Ask ARGIA</p>'))
    return ('<div class="card"><h2 data-en="Ask ARGIA - who may ask" data-es="Ask ARGIA - quién puede preguntar">'
            'Ask ARGIA - who may ask</h2><p class="note">'
            f'<code>{html.escape(ASK_ALLOW)}</code>, read live by the assistant (v187.5). '
            'Edit the file to change it; a table-backed editor comes with the People drawer.</p>'
            + body + '</div>')


def cfe_status_card():
    st = _rows("SELECT coalesce(heartbeat_ts::text,''), coalesce(probe_status,''),"
               " coalesce(probe_rows::text,''), coalesce(sent_month,''), coalesce(last_csv,''),"
               " coalesce(last_csv_result,''), updated_at::text FROM cfe_pipeline_status WHERE id=1;")
    kv = ''
    if st and st[0][0] != '__error__' and len(st[0]) >= 7:
        h, ps, pr, sm, lc, lr, up = st[0]
        kv = ('<table class="kv">'
              f'<tr><td>Heartbeat (Pi probe)</td><td>{html.escape(h) or " - "}</td></tr>'
              f'<tr><td>Probe status</td><td>{html.escape(ps) or " - "} ({html.escape(pr) or "0"} rows)</td></tr>'
              f'<tr><td>Sent month</td><td>{html.escape(sm) or " - "}</td></tr>'
              f'<tr><td>Last CSV</td><td>{html.escape(lc) or " - "} - {html.escape(lr) or " - "}</td></tr>'
              f'<tr><td>Updated</td><td>{html.escape(up)}</td></tr></table>')
    else:
        kv = '<p class="note">no pipeline status row yet</p>'
    latest = _rows("SELECT tariff_code, region, max(month)::text, count(*) FROM cfe_tariff"
                   " GROUP BY 1,2 ORDER BY 1,2;")
    return ('<div class="card"><h2 data-en="CFE tariff status" data-es="Estado de tarifas CFE">CFE tariff status</h2>'
            + kv + '<h2 style="margin-top:12px">Loaded tariffs (cfe_tariff)</h2>'
            + _table(['Tariff', 'Region', 'Latest month', 'Rows'], latest) + '</div>')


def cfe_push_card():
    rows = _rows("SELECT script, status, started_at::text, coalesce(left(error,100),'')"
                 " FROM sync_run WHERE script LIKE 'cfe%' ORDER BY id DESC LIMIT 8;")
    return ('<div class="card"><h2 data-en="Engine push - last runs" data-es="Envío al Engine - últimas ejecuciones">'
            'Engine push - last runs</h2><p class="note">cfe_ingest / cfe_push as recorded in sync_run.</p>'
            + _table(['Job', 'Status', 'Started', 'Error'], rows) + '</div>')


def jobs_card():
    try:
        out = subprocess.run(['systemctl', 'list-timers', '--all', '--no-pager', '--output=json', 'argia-*'],
                             capture_output=True, text=True, timeout=20).stdout
        failed = subprocess.run(['systemctl', '--failed', '--no-legend', '--plain'],
                                capture_output=True, text=True, timeout=20).stdout
    except Exception as e:
        return f'<div class="card"><h2>Jobs &amp; timers</h2><p class="note">systemctl unavailable: {html.escape(str(e)[:120])}</p></div>'
    timers = cat.parse_timers(out)
    bad = cat.parse_failed_units(failed)
    head = ('<p class="ok" data-en="No failed ARGIA units." data-es="Ningún servicio ARGIA fallido.">No failed ARGIA units.</p>'
            if not bad else '<p class="bad">FAILED: ' + html.escape(', '.join(bad)) + '</p>')
    rows = [[t['unit'].replace('.timer', ''), t['next'] or ' - ', t['left'], t['last'] or ' - ', t['passed']]
            for t in timers]
    return ('<div class="card"><h2 data-en="Jobs &amp; timers" data-es="Tareas y temporizadores">Jobs &amp; timers</h2>'
            + head + _table(['Unit', 'Next (server time)', 'In', 'Last', 'Ago'], rows) + '</div>')


def runs_card():
    rows = _rows("SELECT DISTINCT ON (script) script, status, started_at::text,"
                 " coalesce(left(error,90),'') FROM sync_run ORDER BY script, id DESC;")
    trs = [[r[0], r[1], r[2], r[3]] for r in rows if len(r) >= 4]
    return ('<div class="card"><h2 data-en="Last run of every job (sync_run)" data-es="Última ejecución de cada trabajo">'
            'Last run of every job (sync_run)</h2>' + _table(['Job', 'Status', 'Started', 'Error'], trs) + '</div>')


def backups_card():
    try:
        files = sorted(glob.glob(os.path.join(BACKUP_DIR, '*')), key=os.path.getmtime, reverse=True)[:8]
        rows = [[os.path.basename(f), f'{os.path.getsize(f) / 1e6:.1f} MB',
                 _time.strftime('%Y-%m-%d %H:%M', _time.localtime(os.path.getmtime(f)))] for f in files]
        err = ''
    except OSError as e:
        rows, err = [], f'<p class="note">{html.escape(str(e)[:120])}</p>'
    return ('<div class="card"><h2 data-en="Backups" data-es="Respaldos">Backups</h2>'
            f'<p class="note">Nightly pg_dump + auth DB in <code>{html.escape(BACKUP_DIR)}</code>; the Pi pulls them '
            '(daily 14 kept, weekly 8 kept).</p>' + err + _table(['File', 'Size', 'Written'], rows) + '</div>')


def exports_card():
    rows = _rows("SELECT script, status, started_at::text, coalesce(left(error,90),'') FROM sync_run"
                 " WHERE script IN ('telemetry_archive','archive_month_pg','invoice_publish',"
                 "'report_daily','financial_report_publish') ORDER BY id DESC LIMIT 12;")
    return ('<div class="card"><h2 data-en="Drive exports" data-es="Exportaciones a Drive">Drive exports</h2>'
            '<p class="note">Telemetry CSVs (nightly), monthly archive (2nd of month), invoice annexes, '
            'daily and financial reports - the last runs.</p>'
            + _table(['Job', 'Status', 'Started', 'Error'], rows) + '</div>')


def people_drawer(msg='', once=None):
    d = cat.drawer('people')
    edit_u = (request.args.get('edit') or '').strip()
    ef = edit_form(edit_u) if (edit_u and can_manage(edit_u)) else ''
    sections = [('users', ef + users_table() + add_form()),
                ('access', '<div class="card"><p class="note" data-en="Per-report access is edited '
                           'per user: pick a user above and use Edit access." data-es="El acceso por '
                           'reporte se edita por usuario: elija uno arriba y use Editar acceso.">'
                           'Per-report access is edited per user - pick a user above.</p></div>'),
                ('mail', subscriptions_card()),
                ('ask', ask_allow_card())]
    return page(cat.drawer_page(d, sections), msg=msg, once=once,
                title=('People', 'Personas'), sub=(d['sub_en'], d['sub_es']))


def plants_drawer(msg=''):
    d = cat.drawer('plants')
    sections = [('plants', plants_list_card()), ('inverters', inverters_list_card()),
                ('settings', settings_card(None, True)), ('maintenance', maintenance_card())]
    return page(cat.drawer_page(d, sections), msg=msg, title=('Plants', 'Plantas'),
                sub=(d['sub_en'], d['sub_es']))


_CFE_CACHE = {'at': 0.0, 'html': ''}
CFE_CACHE_SEC = 900


def cfe_explorer_card():
    """Setup › CFE › Tariff explorer (v212): the old /cfe/ page inside
    the portal, plus freshness pill, average-price tiles (GDMTH default)
    and search. cfe_tariff is read-only here; the dataset (~13 months of
    every tariff × region × charge) is cached for 15 minutes so the
    drawer stays quick."""
    import cfe_explorer as CX
    now = _time.time()
    if _CFE_CACHE['html'] and now - _CFE_CACHE['at'] < CFE_CACHE_SEC:
        return _CFE_CACHE['html']
    rows = _rows("SELECT tariff_code, region, to_char(month,'YYYY-MM'), charge_type,"
                 " coalesce(unit,''), value_mxn FROM cfe_tariff"
                 " WHERE month >= (date_trunc('month', now()) - interval '14 months')::date"
                 " ORDER BY month;")
    if rows and rows[0] and rows[0][0] == '__error__':
        return f'<div class="card"><h2>CFE tariff explorer</h2><p class="note">unavailable: {html.escape(rows[0][1])}</p></div>'
    cov = _rows("SELECT to_char(month,'YYYY-MM'), source, tariff_code FROM cfe_tariff"
                " WHERE source='cfe_scrape';")
    through = CX.verified_through(cov if cov and cov[0][0] != '__error__' else [])
    ds = CX.build_dataset(rows, upto=through)
    healthy = None
    st = _rows("SELECT (now() - heartbeat_ts) < interval '48 hours', coalesce(probe_status,''),"
               " coalesce(last_csv_result,'') FROM cfe_pipeline_status WHERE id = 1;")
    if st and len(st[0]) >= 3 and st[0][0] != '__error__':
        healthy = (st[0][0] == 't' and st[0][1] == 'ok' and st[0][2] != 'rejected')
    tone, en, es = CX.freshness(through, _dt.date.today(), healthy)
    src = _rows("SELECT source, to_char(max(month),'YYYY-MM'), max(loaded_at)::date::text"
                " FROM cfe_tariff GROUP BY source ORDER BY source;")
    note = ' · '.join(f'{r[0]}: through {r[1]} (loaded {r[2]})' for r in src
                      if len(r) == 3 and r[0] != '__error__')
    out = CX.explorer_html(ds, tone, en, es, sources_note=note, through=through)
    _CFE_CACHE.update(at=now, html=out)
    return out


def cfe_drawer(msg=''):
    """v214: every signed-in user gets the explorer; the pipeline status
    and Engine-push cards stay with global admins."""
    d = dict(cat.drawer('cfe'))
    me, is_global, org = actor()
    sections = [('explorer', cfe_explorer_card())]
    if is_global:
        sections += [('status', cfe_status_card()), ('push', cfe_push_card())]
    else:
        d['tabs'] = [tb for tb in d['tabs'] if tb[0] == 'explorer']
        d['sub_en'], d['sub_es'] = ('CFE industrial tariffs - every scheme, region and charge, as CFE publishes them.',
                                    'Tarifas industriales CFE - cada esquema, región y cargo, como las publica CFE.')
    return page(cat.drawer_page(d, sections), msg=msg, title=('CFE & tariffs', 'CFE y tarifas'),
                sub=(d['sub_en'], d['sub_es']))


def system_drawer(msg=''):
    d = cat.drawer('system')
    sections = [('jobs', jobs_card()), ('runs', runs_card()), ('backups', backups_card()),
                ('exports', exports_card()), ('usage', stats_table()),
                ('sources', cat.sources_card_html(_env_switches()))]
    return page(cat.drawer_page(d, sections), msg=msg, title=('System', 'Sistema'),
                sub=(d['sub_en'], d['sub_es']))


DRAWER_PAGES = {'people': people_drawer, 'plants': plants_drawer, 'finance': None,
                'cfe': cfe_drawer, 'system': system_drawer}


def render(msg='', once=None, drawer='people'):
    """Role-aware main page. Global admins land in the catalog (a drawer,
    People by default - where every user action reports back); company
    admins keep the single page over their own users."""
    if not msg:
        msg = (request.args.get('m') or '')[:300]
    me, is_global, org = actor()
    if drawer == 'cfe':                       # v214: open to everyone signed in
        return cfe_drawer(msg=msg)
    if not is_global and not org:
        return page('<div class="card"><p data-en="Your account has no management rights."'
                    ' data-es="Su cuenta no tiene permisos de gestión.">'
                    'Your account has no management rights.</p></div>')
    if is_global:
        if drawer == 'finance':
            return finance_page(msg=msg)
        fn = DRAWER_PAGES.get(drawer) or people_drawer
        return fn(msg=msg, once=once) if fn is people_drawer else fn(msg=msg)
    edit_u = (request.args.get('edit') or '').strip()
    ef = edit_form(edit_u) if (edit_u and can_manage(edit_u)) else ''
    body = (ef + users_table(org=org) + settings_card(org, False)
            + stats_table(org=org) + add_form(org=org))
    return page(body, msg=msg, once=once, title=('Report access setup', 'Gestión de accesos'),
                sub=('Users, passwords and per-report access. Changes apply immediately.',
                     'Usuarios, contraseñas y acceso por reporte. Los cambios aplican de inmediato.'))


def catalog_page(msg=''):
    """The card file itself (global admins)."""
    return page(cat.catalog_home(), msg=msg, title=('Setup catalog', 'Catálogo de configuración'))


def can_manage(target):
    """May the current actor manage the target user?"""
    me, is_global, org = actor()
    if is_global:
        return True
    if not org:
        return False
    c = db()
    row = c.execute('SELECT org, is_admin FROM users WHERE username=?', (target,)).fetchone()
    c.close()
    return bool(row) and row[0] == org and not row[1]


@app.get('/')
def index():
    me, is_global, org = actor()
    if is_global and not _portal_host():
        return catalog_page(msg=(request.args.get('m') or '')[:300])
    return render(drawer='people')           # the portal lands on People (v210)


@app.get('/people/')
def people_index():
    return render(drawer='people')


@app.get('/plants/')
def plants_index():
    return render(drawer='plants')


@app.get('/finance/')
def finance_index():
    return render(drawer='finance')


@app.get('/cfe/')
def cfe_index():
    return render(drawer='cfe')


@app.get('/system/')
def system_index():
    return render(drawer='system')


@app.post('/update')
def update():
    if not check_csrf():
        return stale_page()
    me, is_global, org = actor()
    u = (request.form.get('username') or '').strip()
    if not can_manage(u):
        return render(msg='Not allowed.')
    if is_global:
        level = 'argia' if request.form.get('level') == 'argia' else 'custom'
        reports = ','.join(a for a in request.form.getlist('reports') if a in AREAS)
        adm = 1 if request.form.get('is_admin') else 0
    else:                       # company admin can only toggle company-admin flag
        level, reports, adm = 'custom', org, 0
    padm = 1 if request.form.get('plant_admin') else 0
    c = db()
    admins = active_admins(c)
    if not adm and u in admins and len(admins) == 1:
        c.close()
        return render(msg='Refused: cannot remove admin from the last active admin.')
    n = c.execute('UPDATE users SET level=?, reports=?, is_admin=?, '
                  'plant_admin=?, first_name=?, last_name=?, email=? '
                  'WHERE username=?',
                  (level, reports, adm, padm,
                   clean_name(request.form.get('first_name')),
                   clean_name(request.form.get('last_name')),
                   clean_email(request.form.get('email')), u)).rowcount
    c.commit()
    c.close()
    if not n:
        return render(msg='No such user.')
    sync()
    return render(msg=f'Access updated for {u}.')


@app.post('/suspend')
def suspend():
    if not check_csrf():
        return stale_page()
    u = (request.form.get('username') or '').strip()
    if not can_manage(u):
        return render(msg='Not allowed.')
    c = db()
    row = c.execute('SELECT disabled FROM users WHERE username=?', (u,)).fetchone()
    if not row:
        c.close()
        return render(msg='No such user.')
    new_state = 0 if row[0] else 1
    admins = active_admins(c)
    if new_state and u in admins and len(admins) == 1:
        c.close()
        return render(msg='Refused: cannot suspend the last active admin.')
    c.execute('UPDATE users SET disabled=? WHERE username=?', (new_state, u))
    c.commit()
    c.close()
    sync()
    verb = 'suspended - all sessions are now locked out' if new_state else 're-enabled'
    return render(msg=f'User {u} {verb}.')


def check_csrf():
    return request.form.get('csrf') == CSRF


def stale_page():
    return render(msg='This page was open from before an app update, so the action '
                      'was NOT applied. The page has been refreshed - please repeat '
                      'the action once.'), 409


@app.post('/add')
def add():
    if not check_csrf():
        return stale_page()
    me, is_global, org = actor()
    if not is_global and not org:
        return render(msg='No management rights.')
    u = clean_username(request.form.get('username'))
    if not re.fullmatch(r'[a-z0-9.@_-]{2,64}', u):
        return render(msg='Invalid username.')
    pw = clean_password(request.form.get('password'))
    once = None
    if not pw:
        pw = make_password()
        once = pw
    padm = 1 if request.form.get('plant_admin') else 0
    if is_global:
        level = 'argia' if request.form.get('level') == 'argia' else 'custom'
        reports = ','.join(a for a in request.form.getlist('reports') if a in AREAS)
        uorg = (request.form.get('org') or '').strip().lower()
        uorg = uorg if uorg in PLANTS else ''
        adm = 1 if request.form.get('is_admin') else 0
        if padm and uorg and uorg not in reports and level != 'argia':
            reports = ','.join(x for x in (reports.split(',') + [uorg]) if x)
    else:                       # company admin: locked to own plant, never global
        level, reports, uorg, adm = 'custom', org, org, 0
    c = db()
    try:
        c.execute('INSERT INTO users(username,hash,level,reports,is_admin,'
                  'org,plant_admin,first_name,last_name,email) '
                  'VALUES(?,?,?,?,?,?,?,?,?,?)',
                  (u, hash_pw(u, pw), level, reports, adm, uorg, padm,
                   clean_name(request.form.get('first_name')),
                   clean_name(request.form.get('last_name')),
                   clean_email(request.form.get('email'))))
        c.commit()
    except sqlite3.IntegrityError:
        c.close()
        return render(msg=f'User {u} already exists.')
    c.close()
    sync()
    return render(msg=f'User {u} created. They must type the username '
                      f'exactly as "{u}" - logins are case-sensitive, '
                      f'and the password carries no leading or '
                      f'trailing spaces.', once=once)


@app.post('/settings')
def settings():
    if not check_csrf():
        return stale_page()
    me, is_global, org = actor()
    plant = (request.form.get('plant') or '').strip().lower()
    if plant not in PLANTS or (not is_global and plant != org):
        return render(drawer='plants', msg='Not allowed for that plant.')
    try:
        year = int(request.form.get('year') or 0)
        assert 2024 <= year <= 2040
    except (ValueError, AssertionError):
        return render(drawer='plants', msg='Invalid year.')
    ups = []
    for m in range(1, 13):
        def num(name):
            v = (request.form.get(f'{name}_{m}') or '').strip()
            try:
                return float(v) if v else None
            except ValueError:
                return None
        e, t2 = num('exp'), num('tar')
        if e is None and t2 is None:
            continue
        ups.append((m, e, t2))
    pk = plant.upper()
    for m, e, t2 in ups:
        ev = 'NULL' if e is None else f'{e:.3f}'
        tv = 'NULL' if t2 is None else f'{t2:.4f}'
        psql(f"INSERT INTO contract_monthly(plant_key,year,month,contract_kwh,tariff_mxn) "
             f"VALUES('{pk}',{year},{m},{ev},{tv}) "
             f"ON CONFLICT (plant_key,year,month) DO UPDATE SET "
             f"contract_kwh=COALESCE(EXCLUDED.contract_kwh, contract_monthly.contract_kwh), "
             f"tariff_mxn=COALESCE(EXCLUDED.tariff_mxn, contract_monthly.tariff_mxn);")
    inv = (request.form.get('investment') or '').strip()
    if inv:
        try:
            psql(f"UPDATE plant SET investment_mxn={float(inv):.2f} WHERE plant_key='{pk}';")
        except ValueError:
            pass
    try:
        subprocess.Popen(['systemctl', 'start', 'argia-dashboard.service'])
    except OSError:
        pass
    return render(drawer='plants', msg=f'Settings saved for {pk} ({len(ups)} months). '
                      'Reports are regenerating - refresh them in a minute.')


@app.post('/password')
def password():
    if not check_csrf():
        return stale_page()
    u = (request.form.get('username') or '').strip()
    if not can_manage(u):
        return render(msg='Not allowed.')
    pw = make_password()
    c = db()
    n = c.execute('UPDATE users SET hash=? WHERE username=?', (hash_pw(u, pw), u)).rowcount
    c.commit()
    c.close()
    if not n:
        return render(msg='No such user.')
    sync()
    return render(msg=f'Password reset for {u}.', once=pw)


@app.post('/delete')
def delete():
    if not check_csrf():
        return stale_page()
    u = (request.form.get('username') or '').strip()
    if not can_manage(u):
        return render(msg='Not allowed.')
    c = db()
    admins = [r[0] for r in c.execute('SELECT username FROM users WHERE is_admin=1')]
    if u in admins and len(admins) == 1:
        c.close()
        return render(msg='Refused: cannot delete the last admin.')
    c.execute('DELETE FROM users WHERE username=?', (u,))
    c.commit()
    c.close()
    sync()
    return render(msg=f'User {u} deleted.')


# ---------------------------------------------------------------- self
# Any signed-in user changes their OWN password here. Mounted at
# /account/ behind all.htpasswd (see snippets/argia_auth.conf), so it
# needs no admin rights - unlike /setup/, which stays admin-only.

def account_page(msg='', ok=False, user='', pw_done=False):
    """My account: profile (name, surname, email) + password. One page,
    the only place a user manages their own login."""
    tone = '#137333' if ok else '#c5221f'
    note = (f'<div class="card" style="border-color:{tone}">'
            f'<b>{html.escape(msg)}</b></div>') if msg else ''
    if pw_done:   # password just changed - the form would only confuse
        return page(note + '<div class="card"><p data-en="Your browser '
                    'still holds the old password. The next page you '
                    'open will ask for it again - enter the new one, '
                    'and tick &quot;remember&quot; if your browser '
                    'offers it." data-es="Su navegador aún guarda la '
                    'contraseña anterior. La próxima página le '
                    'preguntará de nuevo - escriba la nueva.">'
                    'Your browser still holds the old password. The '
                    'next page you open will ask for it again - enter '
                    'the new one.</p></div>')
    c = db()
    row = c.execute('SELECT first_name,last_name,email,level,is_admin'
                    ' FROM users WHERE username=?', (user,)).fetchone()
    c.close()
    fname, lname, email, level, adm = row or ('', '', '', '', 0)
    access = ('argia - all reports' if level == 'argia'
              else 'limited to the reports granted to you')
    access_es = ('argia - todos los reportes' if level == 'argia'
                 else 'limitado a los reportes que le fueron asignados')
    profile = f'''<div class="card">
<h2 data-en="My details" data-es="Mis datos">My details</h2>
<p class="note" data-en="Signed in as {html.escape(user)} · {access}{' · admin' if adm else ''}. Your username cannot be changed - ask an ARGIA admin."
 data-es="Sesión de {html.escape(user)} · {access_es}{' · admin' if adm else ''}. El usuario no se puede cambiar - pida a un administrador de ARGIA.">
Signed in as {html.escape(user)} · {access}{' · admin' if adm else ''}.</p>
<form method="post" action="profile">
<input type="hidden" name="csrf" value="{CSRF}">
<p><input type="text" name="first_name" placeholder="first name" maxlength="60"
    value="{html.escape(fname or '')}">
 <input type="text" name="last_name" placeholder="surname" maxlength="60"
    value="{html.escape(lname or '')}">
 <input type="text" name="email" placeholder="email" maxlength="120"
    value="{html.escape(email or '')}"></p>
<p><button class="btn" data-en="Save my details" data-es="Guardar mis datos">Save my details</button></p>
</form>
<p class="note" data-en="Your name is what every page shows in the top-right corner, so anyone can see which account they are using."
 data-es="Su nombre es lo que cada página muestra en la esquina superior derecha, para saber qué cuenta se está usando.">
Your name is what every page shows in the top-right corner.</p></div>'''
    return page(note + profile + f'''<div class="card">
<h2 data-en="Change my password" data-es="Cambiar mi contraseña">Change my password</h2>
<form method="post" action="change">
<input type="hidden" name="csrf" value="{CSRF}">
<p><input type="password" name="current" placeholder="current password" required autocomplete="current-password"></p>
<p><input type="password" name="new" placeholder="new password ({PW_MIN}+ characters)" required autocomplete="new-password">
 <input type="password" name="again" placeholder="repeat new password" required autocomplete="new-password"></p>
<p><button class="btn" data-en="Change password" data-es="Cambiar contraseña">Change password</button></p>
</form>
<p class="note" data-en="Spaces at the start or end are trimmed. Forgot the current one? Ask an ARGIA admin for a reset."
 data-es="Los espacios al inicio o final se eliminan. ¿Olvidó la actual? Pida a un administrador de ARGIA que la restablezca.">
Spaces at the start or end are trimmed. Forgot the current one? Ask an ARGIA admin for a reset.</p></div>''')


@app.get('/account/')
def account():
    u = clean_username(request.headers.get('X-Remote-User'))
    return account_page(user=u)


@app.get('/account/whoami')
def whoami():
    """Who nginx authenticated, for the header chip on the static
    pages. Lives under /account/ so it inherits that location's
    all.htpasswd - no extra nginx rule, and it can never answer for
    an unauthenticated caller."""
    u = clean_username(request.headers.get('X-Remote-User'))
    name, email, adm, level = profile_of(u) if u else ('', '', 0, '')
    r = make_response(json.dumps({
        'user': u, 'name': name, 'email': email,
        'admin': bool(adm), 'level': level}), 200)
    r.headers['Content-Type'] = 'application/json'
    r.headers['Cache-Control'] = 'no-store'
    return r


@app.post('/account/change')
def account_change():
    if not check_csrf():
        return stale_page()
    u = clean_username(request.headers.get('X-Remote-User'))
    if not u:
        return account_page('Not signed in.', user=u), 401
    wait = pw_lock_left(u)
    if wait:
        return account_page(f'Too many wrong attempts - try again in '
                            f'{wait // 60 + 1} minute(s).', user=u), 429
    current = clean_password(request.form.get('current'))
    if not verify_pw(u, current):
        pw_note_fail(u)
        return account_page('Current password is not correct.',
                            user=u), 403
    new = clean_password(request.form.get('new'))
    problem = password_problem(
        new, clean_password(request.form.get('again')), current)
    if problem:
        return account_page(problem, user=u), 400
    c = db()
    c.execute('UPDATE users SET hash=? WHERE username=? AND disabled=0',
              (hash_pw(u, new), u))
    c.commit()
    c.close()
    sync()
    pw_clear_fails(u)
    return account_page(f'Password changed for {u}.', ok=True, user=u,
                        pw_done=True)


@app.post('/account/profile')
def account_profile():
    """A user edits their own name / surname / email. Same identity
    rule as the password route: the account comes from the proxy
    header, never from the form, so nobody can edit anyone else."""
    if not check_csrf():
        return stale_page()
    u = clean_username(request.headers.get('X-Remote-User'))
    if not u:
        return account_page('Not signed in.', user=u), 401
    raw_mail = (request.form.get('email') or '').strip()
    email = clean_email(raw_mail)
    if raw_mail and not email:
        return account_page('That email address does not look valid.',
                            user=u), 400
    c = db()
    n = c.execute('UPDATE users SET first_name=?, last_name=?, email=?'
                  ' WHERE username=? AND disabled=0',
                  (clean_name(request.form.get('first_name')),
                   clean_name(request.form.get('last_name')),
                   email, u)).rowcount
    c.commit()
    c.close()
    if not n:
        return account_page('Account not found.', user=u), 404
    return account_page('Your details were saved.', ok=True, user=u)


@app.get('/healthz')
def healthz():
    return make_response('ok', 200)


if __name__ == '__main__':
    os.makedirs(AUTH_DIR, exist_ok=True)
    seed()
    sync()
    app.run(host='127.0.0.1', port=8511, threaded=True)
