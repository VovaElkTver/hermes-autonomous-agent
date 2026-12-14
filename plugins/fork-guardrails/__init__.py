"""fork-guardrails: policy hooks for Hermes fork work.

v0.3.0 (22.11, DoFirst §3.2 D0): per-feature toggles + log-only mode.
The 27.10 crash-loop recovery could only disable the plugin WHOLE, because
register() wired all five hooks unconditionally and the config entry carried
no per-feature surface — "all or nothing", so the victim of a boot loop got
killed together with the culprit. The settings subtree fixes that:

  plugins.entries.fork-guardrails.settings:
    enabled: bool        master switch (default true)
    log_only: bool       dry-run: verdicts computed + audited, never enforced (default false)
    audit_log: str       JSONL verdict log path (default ~/.hermes/fork-guardrails/audit.jsonl)
    features:           one bool per guard (all default true):
      retry_guard        identical-call failure streak block (3x per turn)
      delegation_gate    delegate_task only after an explicit user ask
      force_push_block   force-push to main/master is forbidden
      outbound_approve   git-push / gh-publish / registry-push / rm-recursive need approval
      approval_window    owner «approve до HH:MM» mints a durable code-side
                         grant (approval_windows.json next to audit.jsonl);
                         while active, outbound escalations short-circuit in
                         code (audit kind=window-approve) with no human card.
                         Owner messages mint/revoke; agent text cannot.
                         mandate_gate stays turn-scoped (23.11 ruling).
      date_context       pre_llm_call "Current date" context injection

Zero settings (or a ctx without get_config) → all features ON, enforcing,
audit ON: byte-compatible with the 0.2.x behavior. Settings are re-read on
every invocation (hot — a config flip needs no gateway restart).

Every verdict (enforced or log-only would-be) is appended as one JSONL line
to audit_log: that stream is the metric surface (e.g. un-sanctioned writes)
the 22.11 critic package requires (DoFirst М.4).

v0.4.0 (23.11, after incident dgx98): remote writes over ssh/scp/rsync/sftp are
detected and recorded to write_ledger.jsonl (host, targets, best-effort md5
before; md5 after lands asynchronously from a daemon thread on success).
v0.4.1 (23.11, owner word): the allowlist BLOCK (M2) and the child scope note
(M4) are REMOVED — nothing in this plugin may require a host allowlist. The
ledger is pure audit: it never blocks and needs no list.

v0.5.0 (23.11, incident dgx98 post-mortem — mechanism, not prompt lists):
the intervention barrier and the remote-write mandate, at the executor:

- auth_epoch: a new owner message bumps a persisted turn counter; turn-scoped
  grants die with the turn (on_session_end) and a new message revokes them —
  "a new message invalidates the old authority to act", mechanically.
- mandate_gate: remote write/delete/export classes (ssh/sftp verb commands,
  scp/rsync in destination position, export = remote source / local sink)
  need an ACTIVE turn grant, else an approval-gate verdict with the action
  CONTRACT (basis / target / target state / boundaries / verification /
  uncertainty). Owner approval = one-shot permission for that call; a
  successful call grants the same session+host+class for the REST OF THE
  TURN only (pre-agreed-plan semantics: no card per step of one turn, but
  the next owner message voids all of it).
- No host allowlist anywhere (owner word 23.11 stands): grants are
  task-scoped, owner-confirmed, epoch-bound — not a static list.
- Op journal: ledger lines carry op_id / turn / op_class in addition to the
  M6 before/after md5 + artifact (host/path) chain.
- Detecting one's own error creates NO permission to fix it: the gate does
  not special-case "repair" motives — every remote mutation needs the card.
v0.5.3 (24.11, ToDo §4 «семафор на проекты и данные»): resource lease —
one directory, one session at a time. git-checkout mixing was one symptom;
the unit of protection is any directory. The first mutating op (git verb
incl. -C/cd targets; write_file/patch inside a tree; shell write verbs and
code writes on parseable paths) mints a lease naming its session; foreign
sessions block with the mechanical alternative (own worktree/subdir, or
findings); a stale lease on a DIRTY git tree is not stealable; scratch trees
(gettempdir root, TMPDIR subtree, plugin dir) are excluded; log-only mode
mints nothing. Two sessions mixing one index is exactly the history damage
this prevents (23.11/24.11).
v0.6.0 (26.11, ToDo «Про́риоцепция» §3, Вл 21.11): every trace the guard emits
carries the session's human-readable name — audit lines, write-ledger records,
lease mint records and foreign-block messages resolve sid → pinned
``sessions.title`` from state.db (read-only, TTL-cached, degrades to the sid).
«Имя сессии — имя, а не хэш», проверяемо в write-пути, не в промпте.
v0.6.1 (26.11, ToDo «Про́риоцепция» §1, Вл 21.11): service lease — мутирующие
операции над systemd-юнитами/docker-контейнерами (start/stop/restart/kill/…)
минтят lease на ресурс ``unit:<name>``; чужая сессия блокируется с именем
владельца; stop владельцем освобождает юнит следующему в очереди; read-only
(status/show/journalctl) не минтят. Регрессия на 21.11: чужой stop serving
:8006 без арбитража = 45 минут простоя. Арбитраж в write-пути ядра, не в
промпте.
v0.6.2 (26.11, ToDo «Про́риоцепция» §4, Вл 21.11): один проект = один
семафор: ``_repo_root_for`` резолвит linked worktree к ГЛАВНОМУ checkout
(git worktree list --porcelain, первый запись) — две сессии в разных checkout
одного проекта теперь блокируются друг другом, как и в подкаталогах.
Регрессия 21.11: main+worktree одного репо писали одновременно.
v0.6.3 (29.11, ToDo «Про́риоцепция» §1 остаток, Вл 21.11): прямой убийца
процессов — ресурс того же арбитража. ``pkill -f <паттерн>`` даёт ресурс
``proc:<паттерн>``, ``fuser -k PORT/tcp`` и ``kill $(lsof -ti:PORT)`` —
``port:<PORT>``; минтся/блоцируются/освобождаются тем же циклом, что юниты.
Два механических блокера без промпта: паттерн, находящийся в /proc/self
cmdline, убивает интерпретатор собственного гейтвея (питфолл 23.11) — блок
всегда; паттерн, пересекающийся с токеном живого чужого lease (unit:NAME,
docker:NAME), блокируется с именем владельца — это класс аварии 21.11, только
без systemctl. read-only pgrep/lsof без kill-глагола не минтят.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import logging
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
from collections import defaultdict

log = logging.getLogger(__name__)

MAX_IDENTICAL_FAILURES = 3
DELEGATION_TOOL = "delegate_task"          # tools/delegate_tool.py
SHELL_TOOLS = {"terminal", "execute_code"}  # execute_code can spawn subprocesses too

# Patterns are a speed bump for the model, not a sandbox (see #73338 discussion).
FORCE_PUSH_PROTECTED = re.compile(
    r"git\s+push\b(?=.*(?:\s--force(?!-with-lease)\b|\s-[a-zA-Z]*f\b|\s\+))(?=.*\b(?:main|master)\b)", re.DOTALL)
OUTBOUND = {
    "git-push": re.compile(r"\bgit\s+push\b"),
    "gh-publish": re.compile(r"\bgh\s+(?:pr\s+(?:create|merge)|release\s+create)\b"),
    "registry-push": re.compile(r"\b(?:docker|podman)\s+push\b|\btwine\s+upload\b|\bnpm\s+publish\b"),
    "rm-recursive": re.compile(r"\brm\s+(?:-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r|-r\s+-f|-f\s+-r|--recursive)\b"),
}
DELEGATION_ASK = re.compile(r"\b(?:sub-?agents?|parallel agents?|delegate|delegation)\b"
                            r"|(?:субагент\w*|суб-агент\w*|сабагент\w*|делег\w*|фан-?аут\w*)",
                            re.IGNORECASE)
DELEGATION_NEG = re.compile(r"\b(?:don'?t|do not|no|never|without)\s+(?:\w+\s+){0,2}(?:sub-?agents?|delegat\w*)"
                            r"|\b(?:без|никаких|не)\s+(?:\w+\s+){0,2}(?:субагент\w*|сабагент\w*|делег\w*|фан-?аут\w*)",
                            re.IGNORECASE)

# ── v0.6.0 approval window ─────────────────────────────────────────────────
# Owner "approve до HH:MM" as a CODE-side durable grant: parsed from the
# owner message at the pre_llm_call seam, stored next to audit.jsonl, and
# consulted IN _decide — the verdict never routes through the LLM, and agent
# tool text can never mint a window (only owner messages reach the parser).
# A grant expires by wall clock and survives gateway restarts. Class words in
# the grant narrow it to those OUTBOUND classes; no class words = all.
# mandate_gate is deliberately NOT covered (23.11 owner ruling keeps remote
# grants turn-scoped). Revoke: owner "отзови окно" / "cancel the approval
# window". Transparency note rides the turn context; the note is cosmetic.
_WINDOWS_FILE = "approval_windows.json"
APPROVAL_WINDOW_GRANT = re.compile(
    r"(?:approve|approval|апрув|одобр[а-яё]*)\b.{0,60}?\bдо\s+(\d{1,2})(?::(\d{2}))?\s*"
    r"(утра|дня|вечера|ночи)?", re.IGNORECASE)
APPROVAL_WINDOW_REVOKE = re.compile(
    r"(?:отзов[а-яё]*|отмен[а-яё]*|сним[а-яё]*|закрой|cancel)\s+(?:мо[ёе]\s+)?окно\b"
    r"|\bокно\b\s*(?:\w+\s+){0,2}?(?:отзов[а-яё]*|отмен[а-яё]*|сним[а-яё]*|закрой)"
    r"|\bокно\b.{0,20}(?:отзован|отменен|отменена|снят|закрыт)"
    r"|\bcancel\s+(?:the\s+)?approval\s+window\b", re.IGNORECASE)
APPROVAL_WINDOW_CLASSES = {
    "git-push": re.compile(r"\b(?:push|пуш\w*)\b", re.IGNORECASE),
    "gh-publish": re.compile(r"\b(?:gh|pull[\s-]?request|pr)\b", re.IGNORECASE),
    "registry-push": re.compile(r"\b(?:docker|podman|registry|twine|npm|образ\w*)\b", re.IGNORECASE),
    "rm-recursive": re.compile(r"\brm\b|удал[а-яё]*|чист[а-яё]*", re.IGNORECASE),
}

_lock = threading.Lock()                     # tool batches run on a thread pool
_failures: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
_delegation_ok: set[str] = set()

# ── v0.3.0 settings surface (plugins.entries.fork-guardrails.settings) ─────
_ctx = None
_FEATURES = ("retry_guard", "delegation_gate", "force_push_block",
             "outbound_approve", "date_context",
             "write_ledger", "auth_epoch", "mandate_gate", "checkout_lease",
             "session_names", "service_lease", "approval_window")
DEFAULT_AUDIT_LOG = "~/.hermes/fork-guardrails/audit.jsonl"
DEFAULT_STATE_DB = "~/.hermes/state.db"
_TURN_STATE_FILE = "auth_state.json"


def _settings() -> dict:
    """Hot-read the settings subtree. Never raises; degrades to 0.2.x defaults."""
    out: dict = {"enabled": True, "log_only": False, "audit_log": DEFAULT_AUDIT_LOG,
                 "state_db": DEFAULT_STATE_DB,
                 "features": {f: True for f in _FEATURES}}
    get = getattr(_ctx, "get_config", None)
    if not callable(get):
        return out
    for key, fallback in (("enabled", out["enabled"]), ("log_only", out["log_only"]),
                          ("audit_log", out["audit_log"]), ("state_db", out["state_db"])):
        try:
            value = get(key, fallback)
        except Exception:
            value = fallback
        out[key] = fallback if value is None else value
    try:
        feats = get("features", None)
        if isinstance(feats, dict):
            for f in _FEATURES:
                if f in feats:
                    out["features"][f] = bool(feats[f])
    except Exception:
        pass
    return out


def _audit(kind: str, decision: dict, tool_name: str, args: dict, kw: dict, s: dict) -> None:
    """One JSONL line per verdict. Audit failure degrades to a log line, never raises."""
    try:
        path = os.path.expanduser(str(s.get("audit_log") or DEFAULT_AUDIT_LOG))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        text = ""
        if tool_name in SHELL_TOOLS:
            text = str((args or {}).get("command") or (args or {}).get("code") or "")[:300]
        rec = {
            "ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "kind": kind,
            "action": (decision or {}).get("action"),
            "rule_key": (decision or {}).get("rule_key"),
            "tool": tool_name,
            "session_id": _sid(kw),
            "session_name": _session_name(s, _sid(kw)),
            "turn_id": kw.get("turn_id") or "",
            "text": text or None,
        }
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as exc:
        log.warning("fork-guardrails audit write failed: %s", exc)


def _sid(kw: dict) -> str:
    return kw.get("session_id") or kw.get("task_id") or "_global"


_NAMES_TTL_S = 30.0
_names_cache: dict[str, tuple[float, str]] = {}


def _session_name(s: dict, sid: str) -> str:
    """Human-readable name for traces (ToDo «Про́риоцепция» §3, Вл 21.11: «имя сессии —
    имя, а не хэш»). The pinned `sessions.title` from state.db when it exists — titles
    are unique across the DB (the title generator dedups with #N), so the title alone
    identifies the session — otherwise the sid. Read-only, TTL-cached, never raises:
    name resolution must never block or crash a guarded call."""
    if not sid:
        return sid
    if not s["features"].get("session_names", True):
        return sid
    now = time.time()
    hit = _names_cache.get(sid)
    if hit is not None and now - hit[0] < _NAMES_TTL_S:
        return hit[1]
    name = sid
    try:
        import sqlite3
        db = os.path.expanduser(str(s.get("state_db") or DEFAULT_STATE_DB))
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
        try:
            row = con.execute("SELECT title FROM sessions WHERE id = ?", (sid,)).fetchone()
        finally:
            con.close()
        if row and row[0] and str(row[0]).strip():
            name = str(row[0]).strip()
    except Exception:
        pass  # unreadable DB = fall back to the hash, the old discipline
    _names_cache[sid] = (now, name)
    return name


# TZ-echo (02.12): sessions born from a gateway service notice (provider-stall echo
# storm) are nobody's work — read-only by default, they must never mint a resource
# lease. Once any human-carrying user message exists the verdict flips for good.
_echo_cache: dict[str, tuple[float, bool]] = {}
_ECHO_TTL_S = 15.0


def _session_is_service_echo(s: dict, sid: str) -> bool:
    if not sid:
        return False
    now = time.time()
    hit = _echo_cache.get(sid)
    if hit is not None and now - hit[0] < _ECHO_TTL_S:
        return hit[1]
    out = False
    try:
        import sqlite3
        db = os.path.expanduser(str(s.get("state_db") or DEFAULT_STATE_DB))
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.0)
        try:
            rows = con.execute(
                "SELECT content FROM messages WHERE session_id = ? AND role = 'user' "
                "AND active = 1 ORDER BY id LIMIT 8", (sid,)).fetchall()
        finally:
            con.close()
        from gateway.service_echo_guard import is_service_echo
        out = bool(rows) and all(is_service_echo(str(r[0] or "")) for r in rows)
    except Exception:
        pass  # unreadable DB or missing guard = the old discipline, never block on it
    _echo_cache[sid] = (now, out)
    return out


def _sig(tool: str, args: dict) -> str:
    return hashlib.sha1(f"{tool}:{json.dumps(args, sort_keys=True, default=str)}".encode()).hexdigest()


def _shell_text(tool_name: str, args: dict) -> str:
    if tool_name == "terminal":
        return str(args.get("command") or args.get("code") or "")
    if tool_name == "execute_code":
        return str(args.get("code") or "")
    return ""


# ── v0.4.1 M6: write ledger (audit trail only; no list, no blocking) ───────
SSH_OPTS_WITH_VALUE = {"-p", "-i", "-F", "-o", "-l", "-c", "-b", "-D", "-J", "-L",
                       "-R", "-W", "-m", "-Q", "-w", "-E", "-e"}
# transport verb, not a prefix of a bigger word (ssh-keygen, rsync:// stay out)
_TRANSPORT_RE = re.compile(r"\b(?:ssh|scp|rsync|sftp)\b(?![-\w])")
# write-class commands run remotely; '> ' redirect counts (bare '2>' stderr does not)
_WRITE_VERB_RE = re.compile(
    r"\b(?:rm|mv|cp|tee|install|mkdir|rmdir|touch|truncate|chmod|chown|dd|kill|pkill|killall"
    r"|usermod|userdel|crontab|systemctl\s+(?:stop|start|restart|enable|disable|mask|unmask|reload|daemon-)"
    r"|apt(?:-get)?\s+(?:install|remove|purge|autoremove)|docker\s+(?:run|compose\s+up))\b"
    r"|(?<![0-9&])>>?(?![=&])")
_REMOTE_EP_RE = re.compile(r"^(?:[\w.+-]+@)?(\[[0-9A-Fa-f:.]+\]|(?![A-Za-z]:)[\w.-]+):")
_ABS_PATH_RE = re.compile(r"(?<![\w~$@])/[\w@.+-]+(?:/[\w@.+-]+)*")

_pending_writes: dict[tuple[str, str, str], dict] = {}
# v0.5.0: turn-scoped mandate grants (session_id -> set of (host, op_class)).
# In-memory by design: a crash/restart loses grants (the safe side — nothing
# resurrects). The PERSISTED half is only the turn counter (auth_state.json),
# so op-journal numbering survives restarts.
_turn_grants: dict[str, set[tuple[str, str]]] = {}
# (sid, turn, sig) -> list[(host, op_class)] for calls that passed the gate
# via an owner approval; post_tool_call(status=ok) converts them into grants.
_gated_calls: dict[tuple[str, str, str], list[tuple[str, str]]] = {}
# (sid, turn, sig) -> short note for context injection (bounded per session)
_mandate_events: dict[tuple[str, str], list[str]] = defaultdict(list)


def _plugin_dir(s: dict) -> str:
    return os.path.dirname(os.path.expanduser(str(s.get("audit_log") or DEFAULT_AUDIT_LOG)))


# ── v0.6.0 approval window: store + verdict helpers (pure code, no LLM) ────
def _aw_file(s: dict) -> str:
    return os.path.join(_plugin_dir(s), _WINDOWS_FILE)


def _aw_save(s: dict, rows: list[dict]) -> None:
    path = _aw_file(s)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(rows, fh)
    os.replace(tmp, path)


def _aw_load(s: dict) -> list[dict]:
    """Active (unexpired) windows; lazy-GC rewrites the file when any died."""
    try:
        with open(_aw_file(s), encoding="utf-8") as fh:
            rows = json.load(fh)
    except Exception:
        # Fail-degrade like every other feature here (audit/turn-state do the
        # same): unreadable or test-guard-refused store = no windows, i.e.
        # legacy card behavior, never a block and never a silent allow.
        return []
    if not isinstance(rows, list):
        return []
    now = time.time()
    alive = [r for r in rows if isinstance(r, dict) and float(r.get("expires_at", 0)) > now]
    if len(alive) != len(rows):
        try:
            _aw_save(s, alive)
        except OSError:
            log.debug("approval-window GC rewrite failed", exc_info=True)
    return alive


def _aw_fmt(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _aw_expiry(hour_s: str, minute_s: str | None, marker: str | None,
               now: float | None = None) -> float:
    """Resolve 'до HH[:MM] [утра|дня|вечера|ночи]' to an epoch deadline.
    'вечера'/'ночи' on a small hour shifts +12; 'утра 12' means midnight-noon
    edge 12->0 is NOT shifted (12 утра = noon); a deadline already past today
    rolls to tomorrow (owner says 'до 8 утра' at 23:53 -> tomorrow 08:00)."""
    ref = now if now is not None else time.time()
    n = datetime.datetime.fromtimestamp(ref)
    hour, minute = int(hour_s), int(minute_s or 0)
    if marker in ("вечера", "ночи") and hour < 12:
        hour += 12
    if marker == "утра" and hour == 12:
        hour = 0
    hour, minute = min(hour, 23), min(minute, 59)
    dt = n.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if dt.timestamp() <= ref:
        dt += datetime.timedelta(days=1)
    return dt.timestamp()


def _aw_parse(msg: str, now: float | None = None) -> dict | None:
    m = APPROVAL_WINDOW_GRANT.search(msg or "")
    if not m:
        return None
    classes = sorted(k for k, pat in APPROVAL_WINDOW_CLASSES.items() if pat.search(msg or ""))
    return {"id": uuid.uuid4().hex[:8],
            "expires_at": _aw_expiry(m.group(1), m.group(2), m.group(3), now),
            "classes": classes,                      # [] = all outbound classes
            "granted_by": "owner-message",
            "message_head": (msg or "").strip()[:160]}


def _aw_pre_message(s: dict, msg: str) -> str | None:
    """pre_llm_call seam: OWNER messages mint/revoke windows. Returns the
    cosmetic active-window note for the turn context; the verdict itself is
    made by _aw_cover() in code. Idempotent on event replay (same head +
    same deadline is not double-minted)."""
    msg = (msg or "").strip()
    if not msg:
        return None
    if APPROVAL_WINDOW_REVOKE.search(msg):
        with _lock:
            rows = _aw_load(s)
            if rows:
                _aw_save(s, [])
                _audit("window-revoke",
                       {"action": "approve", "rule_key": "fork-guardrails:approval-window",
                        "message": f"{len(rows)} window(s) revoked by owner message"},
                       "message", {"user_message": msg[:300]}, {"session_id": ""}, s)
        return None
    win = _aw_parse(msg)
    with _lock:
        rows = _aw_load(s)
        if win is not None and not any(
                r.get("message_head") == win["message_head"]
                and r.get("expires_at") == win["expires_at"] for r in rows):
            rows = rows + [win]
            _aw_save(s, rows)
            _audit("window-grant",
                   {"action": "approve", "rule_key": "fork-guardrails:approval-window",
                    "message": f"window {win['id']} until {_aw_fmt(win['expires_at'])} "
                               f"classes={win['classes'] or ['*all-outbound*']}"},
                   "message", {"user_message": msg[:300]}, {"session_id": ""}, s)
        elif win is not None:
            rows = [r for r in rows if r.get("message_head") == win["message_head"]
                    and r.get("expires_at") == win["expires_at"]]
    if rows:
        return "[approval-window] code-side owner grant active: " + "; ".join(
            f"until {_aw_fmt(r['expires_at'])} "
            f"({', '.join(r['classes']) if r.get('classes') else 'all outbound classes'})"
            for r in rows[:3])
    return None


def _aw_cover(s: dict, class_key: str) -> dict | None:
    now = time.time()
    for r in _aw_load(s):
        if float(r.get("expires_at", 0)) > now and (
                not r.get("classes") or class_key in r["classes"]):
            return r
    return None


def _remote_write_hosts(text: str) -> set[str]:
    """Hosts this shell text WRITES to over a remote transport (best-effort, speed bump not sandbox).
    ssh/sftp: any write verb (or bare shell) after the host. scp/rsync: remote endpoint in
    DESTINATION position (last positional). Downloads (remote source) are reads and never gate."""
    hosts: set[str] = set()
    for m in _TRANSPORT_RE.finditer(text):
        verb = text[m.start():m.end()]
        tail = re.split(r"[;&|\n]", text[m.end():], maxsplit=1)[0]
        try:
            toks = shlex.split(tail)
        except ValueError:
            # unbalanced quotes in the surrounding text (e.g. a print("...") probe):
            # fall back to naive tokenization — a gate that skips on parse errors gates nothing
            toks = tail.split()
        pos: list[str] = []
        i = 0
        while i < len(toks):
            t = toks[i]
            if t.startswith("-") and len(t) > 1:
                i += 2 if (t in SSH_OPTS_WITH_VALUE and i + 1 < len(toks)) else 1
                continue
            pos.append(t)
            i += 1
        if not pos:
            continue
        if verb in ("ssh", "sftp"):
            host, rest = pos[0], " ".join(pos[1:])
            if not re.fullmatch(r"(?:[\w.+-]+@)?[\w.-]+", host):
                continue
            if verb == "sftp" or not rest or _WRITE_VERB_RE.search(rest):
                hosts.add(host)
        else:
            dest = pos[-1]
            ep = _REMOTE_EP_RE.match(dest)
            if ep:
                hosts.add(ep.group(1))
    return hosts


def _remote_write_targets(text: str) -> list[str]:
    """Absolute-path-looking write targets in the remote segments (best-effort, ≤8)."""
    out: list[str] = []
    for m in _TRANSPORT_RE.finditer(text):
        tail = re.split(r"[;&|\n]", text[m.end():], maxsplit=1)[0]
        for p in re.finditer(r"(?<![\w~$@:])/[\w@.+-]+(?:/[\w@.+-]+)*", tail):
            path = p.group(0)
            if path != "/dev/null" and path not in out:
                out.append(path)
    return out[:8]


# ── v0.5.0 M-mechanism: op classes, export detection, turn state, grants ────
_DELETE_VERB_RE = re.compile(r"\b(?:rm|rmdir|mv|truncate|dd)\b")
_LOCAL_SINK_RE = re.compile(r"(?<![0-9&])>(?![=>])\s*\S")


def _remote_write_classes(text: str) -> dict[str, set[str]]:
    """host -> {"write"} / {"delete"} classes this shell text performs REMOTELY.

    Reuses _remote_write_hosts' reach (transport + write-verb or bare shell) and
    splits the class: rm/mv/truncate/rmdir/dd remotely = delete, anything else
    write. Reads stay OUT (no verb, no redirect) — the gate fires on edits,
    not on mentions (17.11 doctrine)."""
    out: dict[str, set[str]] = {}
    for host in _remote_write_hosts(text):
        cls = {"write"}
        m = _TRANSPORT_RE.search(text)
        if m and _DELETE_VERB_RE.search(re.split(r"[;&|\n]", text[m.end():], maxsplit=1)[0]):
            cls = {"delete", "write"}
        out[host] = cls
    return out


def _remote_export_hosts(text: str) -> set[str]:
    """Hosts this shell text EXPORTS data FROM (best-effort, speed bump not sandbox).

    - scp/rsync with a REMOTE endpoint in SOURCE position (not last positional);
    - sftp `get` commands;
    - `ssh <host> <cmd>` whose tail carries a local sink redirect (`> file`) with
      no remote write verb — the remote side only read, the data landed locally.
    """
    hosts: set[str] = set()
    for m in _TRANSPORT_RE.finditer(text):
        verb = text[m.start():m.end()]
        tail = re.split(r"[;&|\n]", text[m.end():], maxsplit=1)[0]
        try:
            toks = shlex.split(tail)
        except ValueError:
            toks = tail.split()
        pos: list[str] = []
        i = 0
        while i < len(toks):
            t = toks[i]
            if t.startswith("-") and len(t) > 1:
                i += 2 if (t in SSH_OPTS_WITH_VALUE and i + 1 < len(toks)) else 1
                continue
            pos.append(t)
            i += 1
        if verb in ("scp", "rsync") and len(pos) >= 2:
            for p in pos[:-1]:  # sources: every positional except the destination
                ep = _REMOTE_EP_RE.match(p)
                if ep:
                    hosts.add(ep.group(1))
        elif verb == "sftp":
            low = " ".join(pos[1:]).lower()
            if re.search(r"\bget\b", low):
                hosts.add(pos[0])
        elif verb == "ssh" and pos:
            rest = " ".join(pos[1:])
            if not _WRITE_VERB_RE.search(rest) and _LOCAL_SINK_RE.search(rest):
                hosts.add(pos[0])
    return hosts


def _load_turn_state(s: dict) -> dict:
    try:
        path = os.path.join(_plugin_dir(s), _TURN_STATE_FILE)
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return {"turn": int(data.get("turn", 0)), "sessions": data.get("sessions") or {}}
    except Exception:
        pass
    return {"turn": 0, "sessions": {}}


def _commit_turn_state(s: dict, st: dict) -> None:
    try:
        path = os.path.join(_plugin_dir(s), _TURN_STATE_FILE)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception as exc:
        log.warning("fork-guardrails turn-state write failed: %s", exc)


def _bump_on_new_message(s: dict, sid: str, kw: dict) -> int | None:
    """v0.5.0 intervention barrier: a NEW owner message bumps the persisted turn
    counter — old turns' grants are already dead (on_session_end cleared them);
    the bump is the audit/revocation record. Returns the new turn or None."""
    msg = (kw.get("user_message") or "").strip()
    if not msg:
        return None
    h = hashlib.sha1(msg.encode("utf-8", "replace")).hexdigest()[:16]
    with _lock:
        st = _load_turn_state(s)
        last = (st.get("sessions") or {}).get(sid) or {}
        if last.get("msg_hash") == h:
            return int(st.get("turn", 0))
        st["turn"] = int(st.get("turn", 0)) + 1
        st.setdefault("sessions", {})[sid] = {"msg_hash": h, "turn": st["turn"]}
        _commit_turn_state(s, st)
        _audit("epoch-bump", {"action": "epoch-bump",
                   "message": f"new owner message — previous turn's mandates void (turn {st['turn']})"},
                "", {}, kw, s)
        return st["turn"]


def _mandate_note(s: dict, sid: str, host_cls: list[tuple[str, str]], turn: int | None) -> None:
    """One bounded context line per gate event (the model-awareness layer; the
    verdict is the mechanism, this is not a substitute for it)."""
    desc = ", ".join(f"{c}@{h}" for h, c in host_cls[:4])
    note = f"- mandate-gate turn {turn}: no permission for {desc} without owner approval; " \
           "new owner message voids the previous turn's grants"
    with _lock:
        ev = _mandate_events[(sid, str(turn) if turn is not None else "")]
        if note not in ev:
            ev.append(note)
            del ev[:-3]


def _ssh_md5(host: str, target: str):
    """Read-only remote md5; never raises. None when it cannot be had."""
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host, "md5sum", "--", target],
            capture_output=True, text=True, timeout=12, check=False)
        if r.returncode == 0 and r.stdout.split():
            return r.stdout.split()[0]
    except Exception:
        return None
    return None


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def _ledger(s: dict, rec: dict) -> None:
    """Append-only write ledger next to the audit log. Never raises (M6)."""
    try:
        if not s["features"].get("write_ledger", True):
            return
        path = os.path.join(_plugin_dir(s), "write_ledger.jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": _now_iso(), **rec}, ensure_ascii=False) + "\n")
    except Exception as exc:
        log.warning("fork-guardrails ledger write failed: %s", exc)


def _git_push_ref(text: str):
    """1c verdict (owner, 14.12): audit-only — the ref/sha token of a
    `git push <remote> <ref>` command, so the write ledger can answer 'which
    push ran under which owner window'. Raw token, no resolution, NO enforcement
    change (granularity of the owner window stays class-based: verdict 1a-b
    explicitly not taken)."""
    m = re.search(r"\bgit\s+push\s+(?:-\S+\s+)*(?P<remote>\S+)\s+(?P<ref>\S+)",
                  text or "")
    return m.group("ref") if m else None


def _remote_write_record(text: str, tool_name: str, args: dict, kw: dict, s: dict) -> None:
    """M6 ledger preflight + v0.5.0 op-journal fields. Pure audit: no allowlist,
    no verdict, never blocks (the mandate gate is a SEPARATE feature)."""
    hosts = set(_remote_write_hosts(text)) | _remote_export_hosts(text)
    if not hosts:
        return
    targets = _remote_write_targets(text)
    single = (next(iter(hosts)), targets[0]) if (len(hosts) == 1 and len(targets) == 1 and "*" not in targets[0]) else None
    md5, note = None, "skipped: not a single exact target"
    if single:
        md5 = _ssh_md5(*single)
        note = None if md5 else "read failed"
    sid = _sid(kw)
    op_classes = sorted({c for cs in _remote_write_classes(text).values() for c in cs}
                        | ({"export"} if _remote_export_hosts(text) else set()))
    op_id = uuid.uuid4().hex[:12]
    turn_now = int(_load_turn_state(s).get("turn", 0))
    _ledger(s, {"kind": "remote_write", "hosts": sorted(hosts), "targets": targets,
                "cmd": text[:300], "tool": tool_name, "session_id": sid,
                "session_name": _session_name(s, sid), "turn_id": kw.get("turn_id") or "",
                "md5_before": md5, "md5_note": note,
                "op_id": op_id, "op_class": op_classes, "turn": turn_now,
                "git_ref": _git_push_ref(text)})
    with _lock:
        _pending_writes[(sid, kw.get("turn_id") or "", _sig(tool_name, args or {}))] = {
            "hosts": sorted(hosts), "cmd": text[:300], "single": single,
            "op_id": op_id, "op_class": op_classes, "turn": turn_now,
            "git_ref": _git_push_ref(text)}
    return


def _settle_pending_write(tool_name: str, args: dict, kw: dict, s: dict, status: str) -> None:
    """M6 post-fact line for a gated remote write; md5-after asynchronously when a single target is known."""
    key = (_sid(kw), kw.get("turn_id") or "", _sig(tool_name, args or {}))
    with _lock:
        ctxp = _pending_writes.pop(key, None)
    if ctxp is None or not s["features"].get("write_ledger", True):
        return
    _ledger(s, {"kind": "remote_write_result", "status": status, "hosts": ctxp["hosts"],
                "cmd": ctxp["cmd"], "tool": tool_name, "session_id": _sid(kw), "turn_id": kw.get("turn_id") or "",
                "op_id": ctxp.get("op_id"), "op_class": ctxp.get("op_class"), "turn": ctxp.get("turn"),
                "git_ref": ctxp.get("git_ref")})
    if status == "ok" and ctxp.get("single"):
        host, target = ctxp["single"]

        def _after():
            _ledger(s, {"kind": "remote_md5_after", "host": host, "target": target,
                        "md5": _ssh_md5(host, target),
                        "op_id": ctxp.get("op_id"), "op_class": ctxp.get("op_class"), "turn": ctxp.get("turn")})
        threading.Thread(target=_after, daemon=True).start()


def pre_llm_call(**kw):
    s = _settings()
    if not s["enabled"]:
        return {}
    sid, msg = _sid(kw), kw.get("user_message") or ""
    if s["features"]["delegation_gate"]:
        with _lock:
            if DELEGATION_NEG.search(msg):
                _delegation_ok.discard(sid)
            elif DELEGATION_ASK.search(msg):
                _delegation_ok.add(sid)          # consumed by the next successful delegation (post_tool_call)
    window_note = None
    if s["features"].get("approval_window", True):
        # Owner-message grant/revoke is CODE here; the note below is only
        # transparency — disarming the note never disarms the window.
        try:
            window_note = _aw_pre_message(s, msg)
        except Exception:
            log.exception("approval-window: message handling failed; features degrade to none")
    turn = None
    if s["features"]["auth_epoch"]:
        turn = _bump_on_new_message(s, sid, kw)   # None when the message is a repeat of the current one
    if not s["features"]["date_context"]:
        return {"context": window_note} if window_note else {}
    context = f"Current date: {datetime.datetime.now().astimezone():%Y-%m-%d %H:%M %Z}. Verify post-cutoff facts with tools."
    if window_note:
        context = window_note + "\n" + context
    mand: list[str] = []
    if s["features"]["mandate_gate"]:
        with _lock:
            gr = _turn_grants.get(sid, set())
            ev = _mandate_events.get((sid, str(turn) if turn is not None else ""), [])
        if gr:
            mand.append("[mandate-gate] active this turn (owner-approved): "
                        + "; ".join(f"{c} on {h}" for h, c in sorted(gr)))
        if ev:
            mand.extend(ev)
        if mand:
            context += "\n" + "\n".join(mand[:4])
    return {"context": context}


def _decide(tool_name: str, args: dict, kw: dict):
    s = _settings()
    if not s["enabled"]:
        return None
    log_only = bool(s["log_only"])

    def _verdict(decision: dict) -> dict | None:
        """Enforce unless log-only; both modes leave an audit line (the metric surface)."""
        if log_only:
            kind = "would_block" if decision["action"] == "block" else "would_approve"
            _audit(kind, decision, tool_name, args, kw, s)
            log.info("fork-guardrails log-only %s: %s", kind,
                     decision.get("rule_key") or decision.get("message"))
            return None
        kind = "blocked" if decision["action"] == "block" else "approve"
        _audit(kind, decision, tool_name, args, kw, s)
        if decision["action"] == "block":
            try:
                from controller import deny as _deny_mod, scope as _scope_mod, model as _model_mod
                if _deny_mod is not None and _deny_mod.deny_contract_enabled():
                    # scope must be the real permission scope of the session cwd
                    # (omp-review §3.2: s never carries a 'scope' key — resolve it
                    # the same way the barrier does, else the contract field is
                    # always "" and the shape is a lie).
                    _cwd = str((args or {}).get("cwd") or os.getcwd())
                    _conn = _model_mod.connect()
                    try:
                        _sc = _scope_mod.nearest_permission_scope(_conn, _cwd)
                    finally:
                        _conn.close()
                    blk = _deny_mod.deny_block(
                        gate="fork-guardrails",
                        denied={"tool": tool_name},
                        scope=_sc,
                        rule_missing=decision.get("message", ""),
                        options=["read rule_missing", "ask the user"])
                    decision = {**decision, "deny": blk, "message": _deny_mod.render(blk)}
            except Exception:
                pass  # the guard must never break enforcement
        return decision

    sid, turn = _sid(kw), kw.get("turn_id") or ""
    with _lock:
        if s["features"]["retry_guard"] and _failures[(sid, turn)][_sig(tool_name, args)] >= MAX_IDENTICAL_FAILURES:
            return _verdict({"action": "block",
                            "message": f"Identical {tool_name} call failed {MAX_IDENTICAL_FAILURES}x this turn; "
                                       "change approach or ask the user."})
        if s["features"]["delegation_gate"] and tool_name == DELEGATION_TOOL and sid not in _delegation_ok:
            return _verdict({"action": "block",
                            "message": "Delegation is only allowed when the user asks for subagents."})
    text = _shell_text(tool_name, args)
    if s["features"].get("checkout_lease", True):
        _lv = _checkout_gate(tool_name, args, text, kw, s, _verdict)
        if _lv is not None:
            return _lv
    if s["features"].get("service_lease", True):
        _sv = _service_gate(tool_name, text, kw, s, _verdict)
        if _sv is not None:
            return _sv
    if text:
        if s["features"]["force_push_block"] and FORCE_PUSH_PROTECTED.search(text):
            return _verdict({"action": "block",
                            "message": "Force-push to main/master is forbidden in this fork."})
        if s["features"]["write_ledger"]:
            _remote_write_record(text, tool_name, args, kw, s)
        if s["features"]["outbound_approve"]:
            for key, pat in OUTBOUND.items():
                if pat.search(text):
                    rule_key = f"fork-guardrails:{key}"
                    win = _aw_cover(s, key) if s["features"].get("approval_window", True) else None
                    if win is not None:
                        # Code-side owner grant covers this class: no human
                        # card is minted, the call flows, the audit line says why.
                        _audit("window-approve",
                               {"action": "approve", "rule_key": rule_key,
                                "message": f"approval window {win['id']} active until "
                                           f"{_aw_fmt(win['expires_at'])}"},
                               tool_name, args, kw, s)
                        return None
                    return _verdict({"action": "approve", "message": f"{tool_name}: {text[:300]}",
                                     "rule_key": rule_key})
        if s["features"]["mandate_gate"]:
            needed = [(h, c) for h, cs in _remote_write_classes(text).items() for c in cs]
            needed += [(h, "export") for h in _remote_export_hosts(text)]
            if needed:
                sid = _sid(kw)
                with _lock:
                    grants = set(_turn_grants.get(sid, set()))
                missing = [(h, c) for h, c in needed if (h, c) not in grants]
                if missing:
                    hosts_s = ", ".join(sorted({h for h, _ in missing}))
                    cls_s = ", ".join(sorted({c for _, c in missing}))
                    turn_now = int(_load_turn_state(s).get("turn", 0))
                    _mandate_note(s, sid, missing, turn_now)
                    if not log_only:
                        with _lock:
                            _gated_calls[(sid, kw.get("turn_id") or "", _sig(tool_name, args or {}))] = missing
                    return _verdict({
                        "action": "approve", "rule_key": "fork-guardrails:mandate-gate",
                        "message": (
                            f"[mandate-gate] no permission for {cls_s} on {hosts_s} in the current turn. "
                            "A new owner message voids the previous turn's grants, and detecting one's "
                            "own error creates no permission to repair it. FIRST post the contract in "
                            "chat — basis (which owner utterance permits this; if none, ask the owner "
                            "instead of acting), target (host + path), change, target state (if the "
                            "resulting state is unknown, the operation is not permitted), boundaries, "
                            "verification — then re-issue the call; the owner's approval covers THIS "
                            "action only, for this turn.")})
    return None


def pre_tool_call(tool_name: str = "", args: dict | None = None, **kw):
    try:
        return _decide(tool_name, args if isinstance(args, dict) else {}, kw)
    except Exception as exc:                 # host fails OPEN on exceptions
        s = _settings()
        if s["enabled"] and s["log_only"]:
            # log-only must stay zero-impact: diagnose, audit, allow
            _audit("internal_error",
                   {"action": "block", "message": f"fork-guardrails internal error: {exc}"},
                   tool_name, args if isinstance(args, dict) else {}, kw, s)
            log.exception("fork-guardrails pre_tool_call failed (log-only: allowing)")
            return None
        log.exception("fork-guardrails pre_tool_call failed")
        return {"action": "block", "message": f"fork-guardrails internal error: {exc}"}


def post_tool_call(tool_name: str = "", args: dict | None = None, **kw):
    s = _settings()
    if not s["enabled"]:
        return
    sig = _sig(tool_name, args if isinstance(args, dict) else {})
    key = (_sid(kw), kw.get("turn_id") or "")
    status = kw.get("status")
    with _lock:
        if status == "error" and s["features"]["retry_guard"]:
            _failures[key][sig] += 1
        elif status == "ok":
            if s["features"]["retry_guard"]:
                _failures[key].pop(sig, None)
            if s["features"]["delegation_gate"] and tool_name == DELEGATION_TOOL:
                # One-shot: the user's "use subagents" authorises THAT delegation, not the
                # whole session. After a successful dispatch the flag is consumed; a new
                # round needs a fresh ask (negation in pre_llm_call remains an early revoke).
                _delegation_ok.discard(_sid(kw))
        # status == "blocked": a plugin veto, not a tool failure — don't count it
    if status in ("ok", "error") and s["features"]["write_ledger"]:
        _settle_pending_write(tool_name, args if isinstance(args, dict) else {}, kw, s, status)
    if status == "ok" and s["features"]["mandate_gate"]:
        # A successful owner-approved call grants session+host+class for the REST
        # OF THIS TURN only (pre-agreed-plan semantics); on_session_end voids it.
        gkey = (_sid(kw), kw.get("turn_id") or "", sig)
        with _lock:
            granted = _gated_calls.pop(gkey, None)
        if granted:
            with _lock:
                _turn_grants.setdefault(_sid(kw), set()).update(granted)
            _audit("mandate-grant", {"action": "grant",
                                      "message": f"{_sid(kw)}: {[f'{c} on {h}' for h, c in granted]} for the rest of this turn"},
                   tool_name, args if isinstance(args, dict) else {}, kw, s)


# ── v0.5.3 resource lease: one directory, one session (ToDo §4 «проекты и
# данные»). git-checkout был лишь одним симптомом; единица защиты — каталог:
#   · внутри git-репо ресурс = корень репо (индекс общие — общие и истории);
#   · вне репо ресурс = непосредственный каталог записи (данные, заметки,
#     проекты); read-only ходы lease не трогают;
#   · мусор-ящики исключены: сам temp-root (gettempdir, TMPDIR), содержимое
#     TMPDIR-дерева, каталог плагина (leases/audit живут там же).
# Первый изменяющий ход выписывает lease на сессию; чужая сессия блокируется
# с механической альтернативой (свой подкаталог/worktree или findings);
# stale-lease на грязном git-дереве не угоняется; log-only полностью инертен.
CHECKOUT_TTL_S = 1800.0
# v0.6.2 source-reclaim: a lease minted OVER a prior holder records
# took_over_from; that original owner may take the resource back once the
# borrower has been silent for the grace window (a live borrower renews ts on
# every write). Short-lived machine sessions (plan forks, subagents, headless
# runs) used to park the parent behind a full 30-min TTL after joining —
# 65 block events since 25.11, all the same shape. The dirty-tree gate still
# applies: reclaim never mixes writers.
LEASE_SOURCE_RECLAIM_GRACE_S = 300.0
_GIT_MUTATING_RE = re.compile(
    r"\bgit\b[^\n;|&]*?\b(checkout|switch|commit|add|merge|rebase|reset|stash|clean|apply|cherry-pick|restore)\b")
_FILE_WRITE_TOOLS = {"write_file", "patch"}
_SHELL_WRITE_TOOLS = ("terminal", "execute_code")
_LOCAL_WRITE_VERB_RE = re.compile(
    r"(?:^|[;&|]\s*)(?:sudo\s+)?(?:rm|mv|cp|rsync|install|touch|mkdir|rmdir|truncate|tee)\b"
    r"|>>?\s*(?!&)([^\s;|&<>]+)"
    r"|\bsed\s+-i\b")
_CODE_WRITE_RE = re.compile(
    r"write_text|write_bytes|os\.replace|os\.rename|os\.makedirs|os\.mkdir|"
    r"shutil\.(?:copy|move|rmtree|mkd)|open\([^)]{0,200}?[\"'][wa]")
_PATH_TOKEN_RE = re.compile(r"(?:~?/[A-Za-z0-9_][A-Za-z0-9._~/+-]*)")
_REPO_CACHE: dict[str, str] = {}


def _repo_root_for(path: str) -> str:
    """realpath of the git toplevel containing ``path``; "" when not in a repo."""
    path = os.path.expanduser(str(path or ""))
    probe = path if os.path.isdir(path) else (os.path.dirname(path) or ".")
    key = os.path.abspath(probe)
    hit = _REPO_CACHE.get(key)
    if hit is not None:
        return hit
    root = ""
    try:
        r = subprocess.run(["git", "-C", key, "rev-parse", "--show-toplevel"],
                           capture_output=True, text=True, timeout=5, check=False)
        root = os.path.realpath(r.stdout.strip()) if r.returncode == 0 else ""
    except Exception:
        root = ""
    if root:
        # One project = one semaphore (proprioception §4, 21.11): a linked
        # worktree is the SAME project as its main checkout — resolve there.
        try:
            w = subprocess.run(["git", "-C", key, "worktree", "list", "--porcelain"],
                               capture_output=True, text=True, timeout=5, check=False)
            first = next((l[len("worktree "):] for l in w.stdout.splitlines()
                          if l.startswith("worktree ")), "")
            if first and w.returncode == 0:
                root = os.path.realpath(first)
        except Exception:
            pass
    _REPO_CACHE[key] = root
    return root


def _git_target_dir(text: str) -> str:
    """Best-effort target dir of a git mutation: `-C <path>` wins, else the
    last `cd <path>`. Constructed-command bypasses remain possible
    (cooperative wall, visible in audit)."""
    m = re.search(r"git\b[^\n;|&]*?\s-C\s+([^\s;|&]+)", text)
    if m:
        return os.path.expanduser(m.group(1))
    cd = re.findall(r"(?:^|[;&|])\s*cd\s+([^\s;&|]+)", text)
    return os.path.expanduser(cd[-1]) if cd else ""


_SYSTEM_ROOTS = ("/dev", "/proc", "/sys", "/etc", "/usr", "/bin", "/sbin",
                 "/lib", "/lib64", "/run", "/boot")


def _is_system_path(resource: str) -> bool:
    """System drawers are nobody's project — `2>/dev/null` must not lease /dev
    to a session (24.11 probe leak: /etc and /dev got exactly that)."""
    return any(resource == r or resource.startswith(r + "/") for r in _SYSTEM_ROOTS)


def _excluded_dirs(s: dict) -> set[str]:
    import tempfile
    out = {os.path.realpath(tempfile.gettempdir()), _plugin_dir(s)}
    td = os.environ.get("TMPDIR")
    if td:
        out.add(os.path.realpath(td))
    return {d for d in out if d}


def _resource_for(path: str, s: dict) -> str:
    """Directory that owns a write to ``path``; "" when nothing must be leased."""
    path = os.path.expanduser(str(path or ""))
    if not path:
        return ""
    repo = _repo_root_for(path)
    if repo:
        resource = repo
    else:
        full = os.path.realpath(path)
        resource = full if os.path.isdir(full) else os.path.dirname(full)
    excl = _excluded_dirs(s)
    if not resource or resource in excl or _is_system_path(resource):
        return ""
    td = os.environ.get("TMPDIR")
    if td and resource.startswith(os.path.realpath(td) + os.sep):
        return ""  # explicit scratch tree = nobody's project
    return resource


def _lease_file(s: dict, resource: str) -> str:
    import hashlib
    digest = hashlib.sha1(os.path.realpath(resource).encode()).hexdigest()[:16]
    return os.path.join(_plugin_dir(s), "leases", digest + ".json")


def _read_lease(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.loads(fh.read())
        return data if isinstance(data, dict) and data.get("session_id") else None
    except Exception:
        return None


def _git_out(repo: str, *argv: str) -> str:
    try:
        r = subprocess.run(["git", "-C", repo, *argv], capture_output=True, text=True,
                           timeout=10, check=False)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""


def _lease_decide(resource: str, sid: str, tool_name: str, args: dict, kw: dict,
                  s: dict, _verdict) -> dict | None:
    lf = _lease_file(s, resource)
    lease = _read_lease(lf)
    now = time.time()
    holder = str((lease or {}).get("session_id") or "")
    holder_name = _session_name(s, holder) if holder else ""
    if lease and holder == sid:
        if not s["log_only"]:
            lease["ts"] = now
            try:
                with open(lf, "w", encoding="utf-8") as fh:
                    json.dump(lease, fh)
            except Exception:
                pass
        return None
    lease_age = now - float((lease or {}).get("ts") or 0)
    source_reclaim = bool(lease) and str(lease.get("took_over_from") or "") == sid \
        and lease_age >= LEASE_SOURCE_RECLAIM_GRACE_S
    if lease and lease_age < CHECKOUT_TTL_S and not source_reclaim:
        hint = "" if not lease.get("took_over_from") else \
            f"(took over from {lease['took_over_from']!r} — that owner reclaims after " \
            f"{int(LEASE_SOURCE_RECLAIM_GRACE_S)}s of silence) "
        return _verdict({"action": "block", "rule_key": "fork-guardrails:resource-lease",
                         "message": f"{resource} is leased to {holder_name!r} "
                                    f"(branch {lease.get('branch')!r}, active "
                                    f"{int(lease_age)}s ago). {hint}Do not write from two "
                                    "sessions into one directory: take your own worktree/subdir or "
                                    "return findings; mixed writers on one index is what broke 23.11/24.11."})
    if lease and (lease_age >= CHECKOUT_TTL_S or source_reclaim):
        # stale lease (or source reclaim) — steal only off a clean git tree
        top = _git_out(resource, "rev-parse", "--show-toplevel").strip()
        if top == os.path.realpath(resource):
            dirty = [l[3:] for l in _git_out(resource, "status", "--porcelain=v1").splitlines() if l.strip()][:20]
            if dirty:
                return _verdict({"action": "block", "rule_key": "fork-guardrails:lease-dirty",
                                 "message": f"{resource}: stale lease of {holder_name!r}, but the tree is "
                                            f"dirty ({len(dirty)} paths, e.g. {', '.join(dirty[:4])}). The old "
                                            "owner must commit/clean first; stealing a dirty tree is how "
                                            "histories got mixed 23.11/24.11."})
    if s["log_only"]:
        return None
    if _session_is_service_echo(s, sid):
        # TZ-echo (02.12) req 3: an echo/error session mints no catalog lease —
        # the 22:13:46 case, where stall-echo sessions held the lease that blocked
        # the real worker's ff+push. Read-only by default; a human message lifts it.
        return _verdict({"action": "block", "rule_key": "fork-guardrails:echo-readonly",
                         "message": f"{resource}: session {_session_name(s, sid)!r} was born from a "
                                    "gateway service notice (stall echo, TZ-echo 02.12) and is "
                                    "read-only by default — it mints no lease here. A real message "
                                    "to that session, or the real owner working on {resource}, "
                                    "lifts this.".replace("{resource}", resource)})
    os.makedirs(os.path.dirname(lf), exist_ok=True)
    rec = {"session_id": sid, "name": _session_name(s, sid),
           "resource": resource, "tool": tool_name,
           "branch": _git_out(resource, "rev-parse", "--abbrev-ref", "HEAD").strip() or "-",
           "ts": now, "took_over_from": holder or None}
    try:
        with open(lf, "w", encoding="utf-8") as fh:
            json.dump(rec, fh)
    except Exception:
        return None
    _audit("lease_reclaim" if source_reclaim else "lease_acquire",
           {"action": "allow", "rule_key": "fork-guardrails:resource-lease",
            "message": f"{sid} -> {resource}@{rec['branch']}"}, tool_name, args, kw, s)
    return None


def _checkout_gate(tool_name: str, args: dict, text: str, kw: dict, s: dict, _verdict):
    """Directory leases enforced at the executor. Detection is best-effort for
    shell/code text (verbs, redirects, quoted paths); file-tool paths are
    exact. Misses leave the old discipline — hits never double-write."""
    sid = _sid(kw)
    if not sid or sid == "unknown":
        return None
    resources: list[str] = []
    if tool_name in _FILE_WRITE_TOOLS:
        resources.append(_resource_for(str((args or {}).get("path") or ""), s))
    elif tool_name in _SHELL_WRITE_TOOLS and text:
        if _GIT_MUTATING_RE.search(text):
            resources.append(_resource_for(_git_target_dir(text)
                                           or str((args or {}).get("cwd") or os.getcwd()), s))
        if tool_name == "terminal":
            if _LOCAL_WRITE_VERB_RE.search(text):
                for tok in _PATH_TOKEN_RE.findall(text)[:8]:
                    resources.append(_resource_for(tok, s))
        elif text.count(chr(10)) > 0 or text.count(chr(92)) > 2:  # multi-line / escaped = code
            if _CODE_WRITE_RE.search(text):
                for q in re.findall(r"[\"'](~?/[A-Za-z0-9_][^\"']*)[\"']", text)[:8]:
                    resources.append(_resource_for(q, s))
    seen: set[str] = set()
    for r in resources:
        if not r or r in seen:
            continue
        seen.add(r)
        out = _lease_decide(r, sid, tool_name, args, kw, s, _verdict)
        if out is not None:
            return out
    return None


# ── v0.6.1 service lease (proprioception §1, 21.11 incident: foreign stop of
#    :8006 serving left it down 45 min). Mutating ops on systemd units / docker
#    containers mint a lease; a foreign session is blocked with the holder NAME;
#    owner stop releases the unit for the next arrival in the queue.
_SERVICE_MUTATIONS = {"start", "stop", "restart", "reload", "try-restart",
                      "reload-or-restart", "kill", "enable", "disable",
                      "mask", "unmask"}
_SERVICE_SEGMENT_SPLIT = re.compile(r"[;&|]{1,2}|\$\(")


def _service_ops(text: str):
    """Yield (resource, verb) for mutating service ops mentioned in a command."""
    out = []
    for seg in _SERVICE_SEGMENT_SPLIT.split(text or ""):
        toks = seg.split()
        if "systemctl" in toks:
            i = toks.index("systemctl")
            rest = [t for t in toks[i + 1:] if not t.startswith("-")]
            if not rest or rest[0] not in _SERVICE_MUTATIONS:
                continue  # status/show/is-active/list-* are read-only: no mint
            verb, units = rest[0], rest[1:]
            for u in units:
                if re.fullmatch(r"[A-Za-z0-9@:._-]+(\.service|\.socket|\.timer|\.mount)?", u):
                    out.append((f"unit:{u}", verb))
        elif "docker" in toks and len(toks) > 1 and toks[toks.index("docker") + 1] in ("stop", "restart", "kill"):
            verb = toks[toks.index("docker") + 1]
            for u in [t for t in toks[toks.index("docker") + 2:] if not t.startswith("-")]:
                out.append((f"docker:{u}", verb))
    return out


def _self_cmdline() -> str:
    """argv of the process hosting this plugin (the gateway itself). Test hook."""
    try:
        with open("/proc/self/cmdline", "rb") as fh:
            return fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


_PORT_KILL_RES = (
    re.compile(r"\bkill\b[^\n;|&]*?\(?\s*lsof\s+[^\n)]*?:\s*(\d+)"),          # kill $(lsof -ti:8006)
    re.compile(r"lsof\s+[^\n|;&]*?:\s*(\d+)[^\n|;&]*\|\s*xargs\b[^\n|;&]*\bkill\b"),
    re.compile(r"\bfuser\b[^\n;|&]*?(\d+)/(?:tcp|udp)"),                        # fuser -k 8006/tcp
)


def _proc_ops(text: str):
    """Yield (resource, verb) for direct process killers (v0.6.3).

    pkill [-f] PATTERN -> proc:PATTERN (verb 'signal': mint/refresh, no release);
    fuser -k PORT/tcp, kill $(lsof -ti:PORT), lsof -ti:PORT | xargs kill ->
    port:PORT (verb 'kill': owner release like systemctl stop). pgrep/lsof
    without a kill verb are read-only and mint nothing.
    """
    out = []
    for seg in _SERVICE_SEGMENT_SPLIT.split(text or ""):
        try:
            toks = shlex.split(seg)
        except ValueError:
            toks = seg.split()
        if "pkill" in toks:
            rest = [t for t in toks[toks.index("pkill") + 1:] if not t.startswith("-")]
            if rest:
                out.append((f"proc:{rest[-1].strip(chr(39) + chr(34))}", "signal"))
    seen = set(out)
    for rx in _PORT_KILL_RES:
        for m in rx.finditer(text or ""):
            item = (f"port:{m.group(1)}", "kill")
            if item not in seen:
                out.append(item)
                seen.add(item)
    return out


def _proc_pattern_conflicts(pattern: str, sid: str, s: dict):
    """Live foreign leases whose resource name collides with a pkill pattern.

    Returns (resource, holder_sid) of the first hit. Token match is one-directional
    (lease token inside the pattern), >=5 chars — 'python' vs 'qwen27b' never hits.
    """
    low = pattern.lower()
    d = os.path.join(_plugin_dir(s), "leases")
    now = time.time()
    try:
        names = os.listdir(d)
    except OSError:
        return None
    for name in names:
        lease = _read_lease(os.path.join(d, name))
        if not lease:
            continue
        holder = str(lease.get("session_id") or "")
        res = str(lease.get("resource") or "")
        if not holder or holder == sid or not res.startswith(("unit:", "docker:")):
            continue
        if (now - float(lease.get("ts") or 0)) >= CHECKOUT_TTL_S:
            continue
        base = res.split(":", 1)[1]
        if "." in base:
            base = base.rsplit(".", 1)[0]  # strip .service/.socket suffix
        toks = [t for t in re.split(r"[-_.@:/]+", base.lower()) if len(t) >= 5]
        if any(t in low for t in toks):
            return (res, holder)
    return None


def _service_gate(tool_name: str, text: str, kw: dict, s: dict, _verdict):
    """Arbitration for services: owner+queue, enforced in the kernel write path."""
    if tool_name not in ("terminal", "execute_code") or not text:
        return None
    ops = _service_ops(text) + _proc_ops(text)
    if not ops:
        return None
    sid = _sid(kw)
    if not sid or sid == "unknown":
        return None
    args = {"command": text[:200]}
    now = time.time()
    for resource, verb in ops:
        if resource.startswith("proc:") and verb == "signal":
            pattern = resource[5:]
            self_cmd = _self_cmdline().lower()
            if len(pattern) >= 4 and not s["log_only"] and pattern.lower() in self_cmd:
                return _verdict({"action": "block", "rule_key": "fork-guardrails:proc-lease",
                                 "message": f"pkill pattern {pattern!r} matches our own interpreter"
                                            " (/proc/self cmdline — this hook runs INSIDE the gateway): "
                                            "it would kill the fleet's own process. Use verified pgrep "
                                            "paths and act by explicit pid (pitfall 23.11)."})
            conflict = _proc_pattern_conflicts(pattern, sid, s)
            if conflict and not s["log_only"]:
                res_l, holder = conflict
                return _verdict({"action": "block", "rule_key": "fork-guardrails:proc-lease",
                                 "message": f"pkill {pattern!r} reaches {res_l} which is leased to "
                                            f"{_session_name(s, holder)!r} (live service lease). Killing "
                                            "another session's process without arbitration is the 21.11 "
                                            ":8006 class. Coordinate with the holder or act on your own pids."})
        lf = _lease_file(s, resource)
        lease = _read_lease(lf)
        holder = str((lease or {}).get("session_id") or "")
        if lease and holder == sid:
            if verb in ("stop", "kill"):
                try:
                    os.unlink(lf)
                except OSError:
                    pass
                _audit("service_lease_release", {"action": "allow",
                        "rule_key": "fork-guardrails:service-lease",
                        "message": f"{sid} released {resource}"},
                        tool_name, args, kw, s)
            else:
                if not s["log_only"]:
                    lease["ts"] = now
                    try:
                        with open(lf, "w", encoding="utf-8") as fh:
                            json.dump(lease, fh)
                    except Exception:
                        pass
            continue
        if lease and (now - float(lease.get("ts") or 0)) < CHECKOUT_TTL_S:
            if s["log_only"]:
                continue
            holder_name = _session_name(s, holder)
            return _verdict({"action": "block", "rule_key": "fork-guardrails:service-lease",
                             "message": f"{resource} is leased to {holder_name!r} (service lease, "
                                        f"active {int(now - float(lease['ts']))}s ago). Stopping another "
                                        "session's service without arbitration is the 21.11 :8006 outage: "
                                        "coordinate with the holder or win the queue; the lease goes stale "
                                        f"after {CHECKOUT_TTL_S}s of holder silence."})
        if s["log_only"]:
            continue
        os.makedirs(os.path.dirname(lf), exist_ok=True)
        rec = {"session_id": sid, "name": _session_name(s, sid), "resource": resource,
               "tool": tool_name, "branch": "service", "verb": verb, "ts": now,
               "took_over_from": holder or None}
        try:
            with open(lf, "w", encoding="utf-8") as fh:
                json.dump(rec, fh)
        except Exception:
            return None
        _audit("service_lease_acquire", {"action": "allow",
                "rule_key": "fork-guardrails:service-lease",
                "message": f"{sid} -> {resource} ({verb})"}, tool_name, args, kw, s)
    return None


def _release_leases(sid: str, s: dict) -> None:
    """Real session teardown: drop every lease this session owns."""
    d = os.path.join(_plugin_dir(s), "leases")
    try:
        names = os.listdir(d)
    except OSError:
        return
    for name in names:
        path = os.path.join(d, name)
        lease = _read_lease(path)
        if lease and lease.get("session_id") == sid:
            try:
                os.unlink(path)
            except OSError:
                pass


def on_session_end(**kw):
    """Fires after EVERY turn (despite the name): drop that turn's retry counters
    and its mandate grants (the intervention barrier — the next owner message
    starts with a clean slate of permissions)."""
    key = (_sid(kw), kw.get("turn_id") or "")
    with _lock:
        _failures.pop(key, None)
        for k in [k for k in _pending_writes if k[:2] == key]:
            _pending_writes.pop(k, None)
        _turn_grants.pop(key[0], None)
        for k in [k for k in _gated_calls if k[:2] == key]:
            _gated_calls.pop(k, None)


def on_session_finalize(**kw):
    """Real session teardown: drop all per-session state."""
    sid = _sid(kw)
    with _lock:
        _delegation_ok.discard(sid)
        for k in [k for k in _failures if k[0] == sid]:
            _failures.pop(k, None)
        for k in [k for k in _pending_writes if k[0] == sid]:
            _pending_writes.pop(k, None)
        _turn_grants.pop(sid, None)
        for k in [k for k in _gated_calls if k[0] == sid]:
            _gated_calls.pop(k, None)
        for k in [k for k in _mandate_events if k[0] == sid]:
            _mandate_events.pop(k, None)
    if _settings()["features"].get("checkout_lease", True):
        _release_leases(sid, _settings())


def register(ctx):
    global _ctx
    _ctx = ctx  # settings surface; hooks stay registered even when the master switch is off,
    # so a config flip (enabled/log_only/features) takes effect without a gateway restart
    ctx.register_hook("pre_llm_call", pre_llm_call)
    ctx.register_hook("pre_tool_call", pre_tool_call)
    ctx.register_hook("post_tool_call", post_tool_call)
    ctx.register_hook("on_session_end", on_session_end)
    ctx.register_hook("on_session_finalize", on_session_finalize)
