# Frigate camera alert policy, 2026-11-02

The camera check reports recovered recording gaps as text and performance data.
They do not change Nagios status or send notifications, regardless of hourly
gap count or lost seconds. Frigate recording history remains the source for
reviewing recovered gaps.

Camera freshness defaults are warning-age 600 seconds and critical-age 900
seconds. The check intentionally maps a freshness warning to the same CRITICAL
incident state, so the first stale check begins after about ten minutes without
a new saved recording. Nagios retry attempts delay notification further (about
12 minutes with the existing three attempts and check cadence). The critical
age remains a separately configurable guardrail. Missing/disabled camera or
recording, missing recording files, and container failure remain immediate
faults. Five-minute startup grace remains.

Video corruption, missing/truncated/undecodable expected audio, and A/V timing
faults still require repeated spaced bad samples. A newer good sample resets the
older corruption incident, so old bad clips observed during recovery cannot
page when a newer usable recording exists. Persistent bad samples continue to
alert; isolated failures remain informational. Audio presence/decoding and A/V
timing remain separate counters. Silence remains valid.

All proven camera faults use one CRITICAL incident level. UNKNOWN remains
distinct for failed diagnostics. The separate memory check is unchanged.

Run `python3 check_frigate_test.py` before installation. No Nagios-generated
configuration or service reload is needed for plugin updates. Rollback copies
for these three files are under
`/ssd/docker/frigate/quiet-alerts-20261102/`.
