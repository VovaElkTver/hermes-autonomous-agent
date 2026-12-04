# Port `agent.redact.redact_sensitive_text` to Rust

You're in a Rust crate fast-anything generated for this: `/home/qwen/.hermes/cache/scratch/fa-hermes/.fast/ports/agent.redact.redact_sensitive_text`.
Write `redact_sensitive_text` in `src/lib.rs` so it behaves **exactly** like the Python below, and runs fast.
Only edit files in this folder. Don't touch the Python project.

## The original (agent/redact.py:1474)

```python
def redact_sensitive_text(text: str, *, force: bool = False, code_file: bool = False,
                          file_read: bool = False, secret_file: bool = False,
                          redact_url_credentials: bool = False) -> str:
    """Apply all redaction patterns to a block of text.

    Safe on any string. Enabled by default (``security.redact_secrets: false``
    disables); ``force=True`` is for safety boundaries that must never return
    raw secrets regardless.

    ``redact_url_credentials=True``: also redact credential-named query params
    and the entire URL userinfo (``***:***@``) — off by default because OAuth-callback /
    magic-link / pre-signed URLs must survive ordinary tool flows unchanged.
    ``code_file=True``: skip the ENV/JSON assignment passes for known source
    code (``MAX_TOKENS=***``, ``"apiKey": "test"`` fixtures). ``file_read=True``
    (implies code_file unless ``secret_file``): prefix-matched credentials become a
    non-reusable sentinel (``«redacted:ghp_…»``) instead of a head/tail mask an agent
    could write back into config.yaml as a dead credential.
    Every regex sits behind a cheap substring gate that its pattern requires,
    so the gates are never false-negative.

    Set code_file=True to also skip the Python-repr mapping pass (``{'API_KEY': '…'}``
    fixtures in source); pytest/exception diagnostic lines get a narrow pass in
    redact_terminal_output instead.

    Set file_read=True for file *content* returned to the agent (read_file / search_files / cat). The old
    mask looked like a real-but-truncated key, so an agent reading it from config.yaml and writing it back
    silently corrupted the stored credential into a dead 13-char value → 401 (issue #35519). The sentinel is
    syntactically invalid as a token, so it can't be mistaken for a usable key or written back as one.

    Set ``secret_file=True`` when the caller has already classified the SOURCE as secret-bearing
    (``_is_secret_file_arg``: command reads on the terminal side, resolved tool paths on the
    file side). It re-enables the ENV/JSON/YAML assignment passes that ``file_read`` would
    otherwise skip, so an opaque prefix-less credential assigned to a credential-shaped key is
    masked instead of passed through in cleartext (issue #110567). With ``file_read=True`` those
    assignments are masked with the non-reusable sentinel, so the #35519 write-back hazard stays
    closed. ``secret_file`` is authoritative: it wins over ``code_file``, so a caller cannot be
    fail-open by setting both. Files that are not secret-bearing (any source file, a project's own
    ``config.yaml``) keep the code_file behaviour: ``MAX_TOKENS: 100`` and ``"apiKey": "test"``
    fixtures are untouched.
    """
    if text is None:
        return None
    text = text if isinstance(text, str) else str(text)
    if not text:
        return text
    # Vault secrets are a hard model-egress boundary: scrubbed regardless of the redact_secrets preference.
    text = redact_registered_vault_values(text)
    if not (force or _redact_enabled()):
        return text
    # ``secret_file`` is authoritative: a caller that classified the source as secret-bearing must not
    # be silently fail-open because another flag (code_file, or file_read implying it) was also set.
    code_file = (code_file or file_read) and not secret_file

    # Control/zero-width chars can split a token body so _PREFIX_RE alone misses it.
    if _has_known_prefix_substring(text):
        _prefix_sub = _mask_token_nonreusable if file_read else _mask_token
        # Control/zero-width chars (\\n, \\r, ESC, U+200B, …) split a token body so _PREFIX_RE cannot match
        # across them — a secret smuggled as ``sk-abc\\x1bdef…`` leaks verbatim (issue #77484). Mask such
        # runs by first matching on a control-stripped copy, then re-masking the corresponding span in the
        # original (the stripped copy and the original are aligned 1:1 for non-control chars).
        text = _mask_control_split_tokens(text, _prefix_sub)
        text = _PREFIX_SUB_RE.sub(lambda m: _mask_prefix_match(m, _prefix_sub), text)

    if "." in text:
        _zhipu_sub = _mask_token_nonreusable if file_read else _mask_token
        text = _ZHIPU_API_KEY_RE.sub(lambda m: _zhipu_sub(m.group(1)), text)

    if not code_file:
        text = _redact_assignments(text, mask_nonreusable=file_read)

    # Flags and connection-string keys carry a credential in command text, so they are not
    # gated on code_file: the shape (``--password=`` / ``;AccountKey=``) is unambiguous, and
    # the surfaces that leaked them (approval cards, chat status) run this pass anyway.
    text = _redact_private_key_blocks(text)
    text = _redact_cli_secrets(text, _mask_token_nonreusable if file_read else None)

    if force and "=" in text:
        # ``NAME=user:pass`` under an innocuous name (#125664): shape-only, so force-only — every
        # force=True caller (persistence boundary, debug dumps, session export) is a safety boundary
        # that must not return raw secrets; ordinary flows keep today's pass-through.
        def _basic_pair(m):
            password = m.group(4)
            if password is None or not _BASIC_PAIR_NAME_RE.search(m.group(1)) \
                    or not _is_basic_pair_password(password):
                return m.group(0)
            # ``CHECKSUM=sha256:<hex>``: an algorithm:digest label, not a user:credential pair.
            if m.group(3).lower() in _HASH_ALGO_NAMES:
                return m.group(0)
            # A template or docs placeholder, not a literal credential — the rule
            # _redact_userinfo_passwords applies below.
            if _is_userinfo_placeholder(password):
                return m.group(0)
            return f"{m.group(1)}={m.group(2)}{m.group(3)}:***{m.group(2)}"
        text = _BASIC_PAIR_ASSIGN_RE.sub(_basic_pair, text)

    if "uthorization" in text or "UTHORIZATION" in text:  # cheapest gate over every casing
        text = _AUTH_HEADER_RE.sub(lambda m: m.group(1) + (m.group(2) or "") + _mask_token(m.group(3)), text)

    if ":" in text:
        text = redact_header_credentials(text)
        text = _TELEGRAM_RE.sub(lambda m: f"{m.group(1) or ''}{m.group(2)}:***", text)

    # Database connection string passwords. With code_file=True, a password group that is a pure ``{...}``
    # brace expression is an f-string template reference (e.g. f"postgresql://{user}:{pass}@{host}"), not a
    # literal credential — preserve it. Literal passwords are still redacted. The regex forbids whitespace
    # in the password group, so a single-line template's group(2) is exactly the brace expression. See issue
    # #33801.
    if "://" in text:
        text = _redact_url_credentials(text, code_file)
    if force and "//" in text:
        text = _NETWORK_PATH_USERINFO_RE.sub(_mask_network_path_userinfo, text)

    # Keyword/value connection strings (``Host=…;Password=…``, libpq ``host=… password=…``):
    # the forms the URL pass above never sees. Gate: a ``password=``/``pwd=`` key in any casing;
    # the per-line companion-key check in _redact_kv_connection_strings keeps prose out.
    if _KV_CONNSTR_GATE_RE.search(text):
        text = _redact_kv_connection_strings(text, code_file)

    if "eyJ" in text:
        text = _JWT_RE.sub(lambda m: _mask_token(m.group(0)), text)

    # A Webapp sign-in link signs a browser in as the user, so its credential is masked whatever the
    # web-URL policy below.
    if "hermes-session=" in text or "/webapp/launch#" in text:
        text = _WEBAPP_LINK_CREDENTIAL_RE.sub(lambda m: m.group(1) + "***", text)

    if redact_url_credentials:  # opt-in; known credential shapes in URLs are caught above
        # NOTE: Web-URL redaction (query params + userinfo + HTTP access-log request targets) is
        # intentionally OFF. Many legitimate workflows pass opaque tokens through query strings — magic-link
        # checkouts, OAuth callbacks the agent is meant to follow, pre-signed share URLs — and
        # blanket-redacting param values by name breaks those skills mid-flow. DB connection-string
        # passwords are still caught by _DB_CONNSTR_RE. The ONE userinfo case still redacted is the
        # colon-less bare-token form ``scheme://TOKEN@host`` (#6396, handled by _URL_BARE_TOKEN_RE in the
        # ``://`` block above): a bare credential in userinfo is never a round-trip workflow token (those
        # live in the query string), so masking it can't break a skill. The ``user:pass@`` form is left to
        # pass through per #34029.
        text = _redact_strict_url_credentials(text)

    if "&" in text and "=" in text:
        text = _redact_form_body(text)

    if "+" in text:
        text = _SIGNAL_PHONE_RE.sub(_redact_phone, text)

    return text
```

## Helpers it calls

Port these as private Rust functions in the same crate (they stay in Python for everyone else).

```python
def _has_known_prefix_substring(text: str) -> bool:
    """Cheap pre-check before the expensive ``_PREFIX_RE``."""
    return any(p in text for p in _PREFIX_SUBSTRINGS)
```

- `_is_basic_pair_password`: read it in agent/redact.py
- `_is_userinfo_placeholder`: read it in agent/redact.py
```python
def _mask_control_split_tokens(text: str, mask_fn) -> str:
    """Mask tokens whose body is split by control/zero-width characters.

    Match on a control-stripped copy, then mask the corresponding span in the
    ORIGINAL — only when that span holds solely token-body and control chars, so
    a match can never cross into another line's unrelated text.

    A credential like ``sk-abc\\x1bdef456…`` or ``ghp_abc\\n123def…`` has its token body interrupted, so the
    contiguous _PREFIX_RE cannot match it and the secret leaks verbatim (issue #77484). ``EXA_API_KEY=*** is
    rejected).
    """
    stripped = _CONTROL_CHARS_RE.sub("", text)
    if stripped == text:
        return text
    orig_idx = [i for i, c in enumerate(text) if not _CONTROL_CHARS_RE.match(c)]
    out, matches = list(text), []
    for m in _PREFIX_RE.finditer(stripped):
        start_orig = orig_idx[m.start(1)]
        end_orig = orig_idx[m.end(1) - 1] + 1
        span = text[start_orig:end_orig]
        # Self-matching fragment AND a span crossing a LINE boundary: do NOT join
        # (``ghp_<tok>\nbutton`` would mask ``button``; the prefix pass handles the
        # fragment). Non-newline controls (ESC, ZWSP) never legitimately sit
        # between a token and prose, so there the join proceeds regardless.
        if ("\n" in span or "\r" in span) and _PREFIX_RE.search(span):
            continue
        # Reject spans containing a non-token char (``sk_abc…\nTAVILY_API_KEY=``
        # matched across lines) and matches running into a ``KEY=`` name.
        if (all(c in _TOKEN_BODY_CHARS or _CONTROL_CHARS_RE.match(c) for c in span)
                and (end_orig >= len(text) or text[end_orig] != "=")):
            matches.append((start_orig, end_orig, mask_fn(m.group(1))))
    for start_orig, end_orig, replacement in reversed(matches):
        out[start_orig:end_orig] = list(replacement)
    return "".join(out)
```

- `_mask_prefix_match`: read it in agent/redact.py
- `_mask_token`: read it in agent/redact.py
```python
def _redact_assignments(text: str, *, mask_nonreusable: bool = False) -> str:
    """ENV / config / JSON / YAML assignment passes (skipped for code files). Passes
    that would match ``token=``/``key=`` URL params skip ``://`` text (web-URL query
    params are intentionally passed through, see redact_sensitive_text).

    ``mask_nonreusable`` masks the assignments with the ``«redacted:…»`` sentinel that
    ``file_read=True`` already uses for prefix-matched credentials. Without it an agent
    that read a secret-bearing file would hold a head/tail mask shaped like a real but
    truncated key and could write it back as a dead credential (#35519)."""
    mask = _mask_token_nonreusable if mask_nonreusable else _mask_token
    if "=" in text:
        text = redact_cookie_assignments(text, mask)
        _redact_env = _assignment_sub(lambda g: f"{g[0]}={g[1]}{mask(g[2])}{g[1]}", check_keyword=True)
        text = _ENV_ASSIGN_RE.sub(_redact_env, text)
        if "://" not in text:  # lowercase names would match URL params
            # Skip URLs — the query string may contain ``token=``/``key=`` params that are intentionally
            # passed through (see note near the bottom of this function; _redact_strict_url_credentials
            # handles the opt-in case). The uppercase regex above is all-caps-only, so it never matches URL
            # params; the lowercase one would (issue #77484).
            text = _ENV_ASSIGN_LOWER_RE.sub(_redact_env, text)
        # The keyword pre-gate is exact and matters: _CFG_DOTTED_RE backtracks
        # quadratically on long unbroken [A-Za-z0-9_.\-] runs.
        # Lowercase/dotted config keys (issue #16413). Skip URLs entirely — web-URL query params are
        # intentionally passed through (see note near the bottom of this function); _DB_CONNSTR_RE still
        # guards connection-string passwords. Extra gate: every _CFG_*_RE match requires a secret keyword in
        # the key, so a text without any secret keyword cannot match — skipping is exact. This matters
        # because _CFG_DOTTED_RE backtracks quadratically on long unbroken [A-Za-z0-9_.\-] runs (e.g.
        # base64/hex blobs in compaction payloads); the linear keyword scan prevents that pathological path
        # on secret-free text.
        if "://" not in text and _CFG_SECRET_WORD_RE.search(text):
            text = _CFG_DOTTED_RE.sub(_redact_env, text)
            text = _CFG_ANCHORED_RE.sub(_redact_env, text)

    if ":" in text and '"' in text:
        for pattern in (_SECRET_HEADER_JSON_RE, _COOKIE_HEADER_JSON_RE):
            text = pattern.sub(lambda m: _redact_json_string_value(m, mask=mask), text)
        for pattern in (_SECRET_HEADER_JSON_UNTERMINATED_RE, _COOKIE_HEADER_JSON_UNTERMINATED_RE):
            text = pattern.sub(lambda m: _redact_unterminated_json_string_value(m, mask=mask), text)
        redact_json = _assignment_sub(lambda g: f'{g[0]}: "{mask(g[1])}"', check_keyword=False)
        text = _JSON_FIELD_RE.sub(
            lambda m: m.group(0) if m.group(1)[1:-1].lower() == "apikey" else redact_json(m), text)
        if '\\"' in text:
            text = _JSON_FIELD_ESCAPED_RE.sub(
                _assignment_sub(lambda g: f'{g[0]}: {g[1]}"{mask(g[2])}{g[1]}"', check_keyword=False), text)
        text = _JSON_ANY_KEY_FIELD_RE.sub(lambda m: _redact_json_affixed_key(m, mask), text)
        if '\\"' in text:
            text = _JSON_ANY_KEY_FIELD_ESCAPED_RE.sub(lambda m: _redact_json_affixed_key_escaped(m, mask), text)

    # Python mapping repr fields ({'API_KEY': '…'}): single-quoted, so the JSON rule
    # above never sees them — the traceback / pytest-introspection leak shape.
    if ":" in text and "'" in text:
        text = _redact_python_repr_fields(text)

    # YAML after JSON; unwrap scalars before the shared assignment gate so
    # quoted programmatic env lookups retain the same exemption as bare ones.
    if ":" in text and "://" not in text:
        def _redact_yaml(m):
            key, sep, value = m.groups()
            quote = value[0] if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0] else ""
            inner = value[1:-1] if quote else value
            # An empty or docs-placeholder scalar (``""``, ``"<your key>"``, ``"${API_KEY}"``) is not
            # a credential; masking it hides what the config expects, as _redact_db already rules.
            if quote and (not inner or _DSN_PW_PLACEHOLDER_RE.fullmatch(inner)
                          or (inner.startswith("{{") and inner.endswith("}}"))):  # Helm/Jinja template
                return m.group(0)
            if not _should_redact_assignment(key, inner, check_keyword=True):
                return m.group(0)
            return f"{key}{sep}{quote}{mask(inner)}{quote}"
        text = _YAML_ASSIGN_RE.sub(_redact_yaml, text)
    return text
```

```python
def _redact_cli_secrets(text: str, mask=None) -> str:
    """Mask credentials written as command-line flags and connection-string keys."""
    def sub(m: "re.Match[str]") -> str:
        return _mask_flag_value(m, mask)

    if "=" in text or " " in text:
        if _CLI_SECRET_FLAG_GATE.search(text):
            text = _CLI_SECRET_FLAG_RE.sub(sub, text)
        if _CLI_LOGIN_GATE.search(text):
            text = _CLI_LOGIN_P_RE.sub(sub, text)
    if _CONNSTR_GATE.search(text):
        text = _CONNSTR_SECRET_KEY_RE.sub(sub, text)
    return text
```

```python
def _redact_enabled() -> bool:
    """Effective redaction switch for the active profile (launch snapshot when no override). Reads
    only in-memory state: the live secret scope and the recorded per-profile policy."""
    from hermes_constants import get_hermes_home_override, hermes_home_key
    if get_hermes_home_override() is None:
        return _REDACT_ENABLED
    home_key = hermes_home_key()
    from agent.secret_scope import current_secret_scope
    scope = current_secret_scope()
    raw = scope.get("HERMES_REDACT_SECRETS") if scope else None
    if raw is None and scope is None:
        # No live scope (the log listener thread formats routed records): the profile's own .env, as
        # its scope would have it. Not recorded yet: redact, since .env may opt the profile back in.
        if home_key not in _ENV_POLICY_BY_HOME:
            return True
        raw = _ENV_POLICY_BY_HOME[home_key]
    if raw is None:
        raw = _CONFIG_POLICY_BY_HOME.get(home_key)
    if raw is None:
        return True
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}
```

- `_redact_form_body`: read it in agent/redact.py
```python
def _redact_private_key_blocks(text: str) -> str:
    """Whole private-key blocks (PEM, base64 PEM, PGP, PuTTY, age). Runs before the
    flag/connection-string passes: those stop a value at whitespace, so masking
    ``AccountKey=-----BEGIN`` first would break the PEM header and leave the body visible."""
    if "-----BEGIN" in text and "-----END" in text:  # no END, no match: skip the quadratic scan
        text = _PRIVATE_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    if "LS0tLS1CRUdJTi" in text:
        text = _B64_PEM_RE.sub(
            lambda m: "[REDACTED PRIVATE KEY]" if _is_b64_pem_key(m.group(0)) else m.group(0),
            text,
        )
    if "END PGP PRIVATE KEY BLOCK" in text:  # no END, no match: skip the quadratic scan
        text = _PGP_PRIVATE_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    if "Private-Lines:" in text:
        text = _PUTTY_PRIVATE_LINES_RE.sub(
            lambda m: m.group(1) + "[REDACTED PRIVATE KEY]" + m.group("eol"), text
        )
    if "AGE-SECRET-KEY-1" in text:
        text = _AGE_SECRET_KEY_RE.sub("[REDACTED PRIVATE KEY]", text)
    return text
```

- `_redact_strict_url_credentials`: read it in agent/redact.py
```python
def _redact_url_credentials(text: str, code_file: bool) -> str:
    """DB connection-string passwords, bare-token and ``user:pass`` URL userinfo (``://`` text only)."""
    def _redact_db(m):
        # code_file: a pure ``{...}`` password is an f-string template reference
        # (f"postgresql://{user}:{pass}@{host}"), not a literal credential.
        pw = m.group(2)
        if code_file and pw.startswith("{") and pw.endswith("}"):
            return m.group(0)
        # Password-only URLs in docs: ``redis://:<password>@`` / ``redis://:${REDIS_PASSWORD}@``.
        if m.group(1).endswith("://:") and _DSN_PW_PLACEHOLDER_RE.fullmatch(pw):
            return m.group(0)
        return f"{m.group(1)}***{m.group(3)}"
    text = _DB_CONNSTR_RE.sub(_redact_db, text)
    text = _URL_BARE_TOKEN_RE.sub(lambda m: f"{m.group(1)}{_mask_token(m.group(2))}{m.group(3)}", text)
    return _redact_userinfo_passwords(text)
```

```python
def redact_registered_vault_values(text: str) -> str:
    """Exact-substring scrub of every vault secret value registered for the current profile."""
    if not isinstance(text, str) or not text:
        return text
    with _VAULT_REDACTION_LOCK:
        bucket = _VAULT_REDACTION_VALUES.get(_vault_scope())
        values = sorted(bucket, key=len, reverse=True) if bucket else ()  # longest first: a substring never shadows its superstring
    for value in values:
        if value in text:
            text = text.replace(value, "«redacted-vault-secret»")
    return text
```

## Real calls

fast-anything recorded 400 real calls (out of 346,084 while the app ran). A few:

```
redact_sensitive_text("2026-12-01 19:03:09,486 INFO gateway.run: response ready: platform=matrix chat=!tmEzGB…  ->  "2026-12-01 19:03:09,486 INFO gateway.run: response ready: …
redact_sensitive_text("2026-12-01 19:08:35,078 INFO gateway.run: response ready: platform=matrix chat=!tmEzGB…  ->  "2026-12-01 19:08:35,078 INFO gateway.run: response ready: …
redact_sensitive_text("2026-12-01 18:52:34,770 INFO gateway.platforms.base: [Matrix] Sending response (1 char…  ->  "2026-12-01 18:52:34,770 INFO gateway.platforms.base: [Matr…
redact_sensitive_text("2026-12-01 19:03:43,692 WARNING gateway.platforms.base: [Matrix] Send failed (attempt …  ->  "2026-12-01 19:03:43,692 WARNING gateway.platforms.base: [M…
redact_sensitive_text("2026-12-01 18:31:53,657 INFO hermes_plugins.platforms__matrix.adapter: [Matrix] reply-…  ->  "2026-12-01 18:31:53,657 INFO hermes_plugins.platforms__mat…
redact_sensitive_text("2026-12-01 18:44:50,616 INFO hermes_plugins.platforms__matrix.adapter: Matrix: sent ev…  ->  "2026-12-01 18:44:50,616 INFO hermes_plugins.platforms__mat…
redact_sensitive_text("2026-12-01 18:56:17,573 INFO hermes_plugins.platforms__matrix.adapter: [Matrix] reply-…  ->  "2026-12-01 18:56:17,573 INFO hermes_plugins.platforms__mat…
redact_sensitive_text("2026-12-01 19:02:59,535 INFO hermes_plugins.platforms__matrix.adapter: Matrix: sent ev…  ->  "2026-12-01 19:02:59,535 INFO hermes_plugins.platforms__mat…
```

100 more recorded calls are held out: verify checks them too and reports a mismatch there without the values.

## Rules

- Same result for every input, edge cases included: empty input, zero, negatives, NaN and infinity, non-ASCII text, very long input. verify tests these too.
- Python `str` indexes by Unicode code point: use `.chars()` (or bytes only after checking `is_ascii()`).
- Python ints don't overflow. `i64` is fine unless the recorded values are bigger.
- Floats must match within 1e-9 of their size (or of the largest value in the same list), and zeros keep their sign: -0.0 is not 0.0. Keep the same order of float operations.
- `.sum()` of an empty float iterator is -0.0 in Rust: start float sums with `fold(0.0, |a, x| a + x)`.
- Where Python raises, raise too (`PyValueError::new_err(...)`, `PyKeyError`, ...).
- Make it fast: no needless allocation or cloning, borrow inputs, `with_capacity`, fast paths for common cases.
- std only, unless a crate clearly pays off. Keep the function and module names as they are.
- Note: calls _has_known_prefix_substring, _is_basic_pair_password, _is_userinfo_placeholder, they get ported together with it.

## Check

Run `cargo check` here. Then fast-anything builds the crate in release mode and replays all 500 recorded calls against it
(`fast-anything verify agent.redact.redact_sensitive_text`).
