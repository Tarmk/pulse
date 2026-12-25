# Alerting

Rules are evaluated every 30 seconds. Each rule looks at one host and reports the conditions that currently hold. The alert engine (`pulse/rules.py`) decides when those conditions become visible alerts, when to send notifications and when an alert is resolved.

## Lifecycle

| Setting | Effect | Default |
|---|---|---|
| `show_after` | How long a condition must hold before the alert is shown | 0–30 min, per rule |
| `grace_s` | How long a condition must be clear before the alert is resolved | 180 s |
| Hysteresis | Threshold rules clear at a lower value than they trigger at | per rule |
| `notify_after` | How long an alert must be active before a notification is sent | 0–15 min, per rule |

Without the grace period and hysteresis, a CPU that hovers between 88% and 92% would raise and resolve an alert every few minutes. With them it produces a single alert that resolves once usage stays below 80% for three minutes. `test_flapping_cpu_is_one_alert_not_a_stream` in `tests/test_rules.py` covers this case.

A warning that is still active when its `notify_after` delay passes is escalated to serious. Each alert sends at most one notification, plus one when it resolves.

## Notifications

The dispatcher (`pulse/notify.py`) applies two limits to non-critical notifications:

- Quiet hours (`quiet_hours = "01:00-08:00"`): notifications are held until the window ends.
- Daily cap (`daily_cap`): notifications beyond the cap are dropped and recorded in the event log.

Critical alerts and resolve messages are always sent.

If a channel fails, it is tried again after 5 seconds, 30 seconds and 2 minutes. A channel that still fails is recorded in the event log.

## Disk forecast

The `disk-trend` rule fits a least-squares line to the last six hours of disk usage for each host. The fit is computed in a single SQL query from `COUNT`, `SUM(x)`, `SUM(y)`, `SUM(xy)` and `SUM(x²)`. If the projected time to 100% is under `disk_full_hours` (default 24), the rule fires. It needs at least two hours of data and ignores flat or shrinking usage.

## Latency baseline

The `latency` rule compares the median TCP connect time over the last five minutes with the median over the last 24 hours (read from the 10-minute rollups). It fires when the recent median exceeds both `latency_floor_ms` and `latency_factor` times the baseline, and needs about six hours of history first.
