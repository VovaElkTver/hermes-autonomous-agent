# Agent division of labor (Вл 19.12)

Два агента одного форка на одном хосте. Вл руками код не трогает.

- **rtx5000** (unit `hermes-gateway-dev`, HERMES_HOME `~/.hermes-dev`): ведёт
  проект в `~/hermes-autonomous-agent-next` — feature-ветки, коммиты.
- **rtx5090** (unit `hermes-gateway.service`, HERMES_HOME `~/.hermes`,
  checkout `~/rtx5090-agent` по юниту): Matrix+Telegram, авторитет по коду
  форка; доставка кода на прод — его исключительная работа.

## Невмешательство в каталоги — в коде агента

Плагин `agent-fence` (v0.1): карта территорий — `territories.yaml` в каталоге
плагина (правка без изменения кода).

- `write_file`/`patch`: точное realpath-совпадение с чужими exclusive-корнями
  (`~/.hermes` + `~/rtx5090-agent` для rtx5000 и зеркально) → нарушение.
- `terminal`/`execute_code`: мутационный глагол + чужой корень в команде →
  нарушение. Speed bump, не sandbox (честная оговорка, как в fork-guardrails).
- Чтения и общие поверхности (state обоих агентов, agency-БД, `~/projects`
  доки, scratch) НЕ фоенсируются.
- v0.1 — log-only неделя наблюдений (`settings.enforce=false`); violations →
  `$HERMES_HOME/state/agent-fence/violations.log`. Энфорс — флагом после
  наблюдения.
- Identity = HERMES_HOME (разведён по systemd-юнитам, не по догадке).
- Незнакомец/пустой HERMES_HOME → fail-open (ломать гейтвей из-за забора —
  нельзя).

Не назначенные каталоги (`~/hermes-agent`, `~/hermes-autonomous-agent`,
`~/hermes-dev`) в v0.1 открыты обоим (deny-list принцип: фоенсируются только
эксклюзивные корни). Whitelist-ужесточение — возможная вторая итерация.