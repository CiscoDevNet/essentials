---
description: CLIs write durations as 7d or P7D and timestamps as RFC 3339, take time windows as --since and --until, name duration flags for what they measure with the unit in the value, resolve relative times to absolute UTC once, and emit only absolute timestamps and integer durations
applyTo: "**/tools/**,**/cli.py,**/commands/**,**/*.sh,**/__main__.py,**/scripts/**"
---

# CLI Time

Applies to **every command-line tool produced in this repo** that takes or prints a time or a
length of time: a window ("the last 7 days", "since Monday"), a length (`--expires-in 7d`,
`--timeout 30s`), or a timestamp in a record. Read with `ess-cli-json-output` (how records are
printed) and `ess-cli-input-and-help` (flags and help).

No standard defines "time since now" as one value. ISO 8601 defines durations (`P7D`) and
RFC 3339 defines timestamps (`2026-11-24T05:00:00Z`), but neither has a concept of "now".
Mature tools all settle it the same way, and so do the CLIs here: **accept a duration or a
timestamp, turn it into an absolute timestamp once, and send, store, and print only absolute
timestamps.**

```bash
tool list --since 7d                          # shorthand duration
tool list --since P7D                         # ISO 8601 duration, same meaning
tool list --since 2026-11-24                  # local midnight
tool list --since 2026-11-24T05:00:00Z        # RFC 3339 timestamp
tool list --since 2026-11-24 --until 2026-11-25
tool token create jdoe --expires-in 30d       # a length counted forward from now
tool sync --timeout 90s                       # a plain length
```

## Notation

| Form | Examples | Meaning |
| --- | --- | --- |
| Shorthand duration | `30s`, `15m`, `12h`, `7d`, `2w` | A length of time |
| ISO 8601 duration | `PT30M`, `PT12H`, `P7D`, `P1W`, `P1DT12H` | A length of time |
| RFC 3339 timestamp | `2026-11-24T05:00:00Z`, `2026-11-24T00:00:00-05:00` | That instant |
| Date or timestamp without an offset | `2026-11-24`, `2026-11-24T09:00` | Local time on the machine running the CLI |

Each flag accepts durations, timestamps, or both, as its section below says. Reject
everything else with exit `2` and a message that lists the accepted forms.

- **Shorthand: a positive integer and one lowercase unit.** `s` seconds, `m` minutes, `h`
  hours, `d` days, `w` weeks. A day is always 24 hours and a week is always 7 days, as in
  Prometheus. No compound values (`1h30m`) and no decimals (`1.5h`); use the ISO form for
  those (`PT1H30M`).
- **No uppercase units.** `M` means months in ISO 8601 (`P1M`) and minutes in Go, so `7M` is
  ambiguous. `7D` and `7H` are rejected too, so case never changes meaning.
- **No months or years.** A month or a year has no fixed length, and silently treating
  `P1M` as 30 days, as Pydantic's `timedelta` does, gives a wrong answer near month ends.
  Reject `P1M` and `P1Y` with a message that says so.
- **No zero durations.** `0d` and `PT0S` are rejected; a flag that can be turned off takes a
  separate switch (`--no-timeout`).
- **No bare numbers.** `--since 7` or `--timeout 30` could mean seconds or days.
- **No natural language** (`yesterday`, `2 weeks ago`). It has no specification, parsers
  disagree, and scripts and agents can't predict it.
- **No date math** (`now-7d`, `now-7d/d`). It belongs to query languages such as Grafana
  and Elasticsearch, and as a flag value it would be a third syntax.

## Resolution

- **Read "now" once per invocation**, then compute every relative value from it, so
  pagination, retries, and batches all use the same window, and an expiry printed by
  `--dry-run` matches the real one.
- **Give a value without an offset the local time zone**, never UTC. A person typing
  `2026-11-24` means their own midnight.
- **Pass absolute timestamps to the backend**, in UTC with a `Z` suffix, such as
  `receivedDateTime ge 2026-11-24T05:00:00Z` in a Microsoft Graph filter. Never send a
  relative value like `days_ago=7`: its result depends on when the request runs and whose
  clock it uses. When a backend field takes a length (`expires_in` in seconds), convert at
  that call with `int(delta.total_seconds())`.
- **Make resolved times visible.** Write them to stderr under `--verbose` as RFC 3339, so a
  person or an agent can rerun the command with absolute values.

## Time windows

- **`--since` and `--until`**, nothing else. These are the names `docker logs`, `journalctl`,
  and `git log` use. Each flag takes either a duration or a timestamp, as `docker logs
  --since` does, so there is no second flag per bound. A duration means now minus that long.
- **`--since` is inclusive and `--until` is exclusive** (`since <= t < until`), so
  consecutive windows tile with no gap or overlap. A date-only `--until` means the start of
  that day.
- **`--since` later than or equal to `--until` is a usage error** (exit `2`).
- **No per-unit flags such as `--days N` or `--hours N`.** `--since 7d` says the same thing.

## Duration flags

Flags that take a length: a lifetime, a timeout, a polling interval, a retention period, a
test run time.

- **Name the flag after what the length measures**: `--expires-in`, `--timeout`,
  `--interval`, `--retention`, `--duration`. The name says how the length applies:
  `--expires-in` counts forward from now, `--timeout` is a plain length.
- **Never put a unit in the flag name** (`--days`, `--retention-days`, `--timeout-seconds`).
  The unit belongs to the value, so one flag takes `30s` and `7d` alike.
- **Durations only.** A timestamp passed to a duration flag is a usage error. When callers
  also need a fixed instant, add a separate flag ending in `-at` (`--expires-at
  2026-12-31T00:00:00Z`), as `kubectl logs` pairs `--since` with `--since-time`. Passing
  both is a usage error.
- **Write defaults in the same notation** (`default="30d"`), so `--help` shows `30d`, not
  `2592000`.
- **A length counted from now becomes an absolute time once**, by the resolution rules
  above, and the output carries that time (`expires_at`), not the length.

## Output

- **Timestamps are RFC 3339 in UTC with a `Z` suffix**, as `ess-cli-json-output` requires.
- **A duration in a record is an integer with the unit in the key**, such as `age_seconds`
  or `ttl_days`, as HTTP (`Retry-After`, `max-age`) and Google's AIP-142 do. Use an ISO 8601
  duration string (`"P7D"`) only when a consumer's schema already expects
  `"format": "duration"`. Input and output differ on purpose: a person or agent typing a
  flag gets the unit in the value (`7d`); a program reading a record gets a plain number
  with the unit in the key.
- **Never let a `timedelta` reach `json.dumps(..., default=str)`.** It prints
  `"7 days, 0:00:00"`, which nothing parses. Convert it with `int(delta.total_seconds())`
  first.
- **Relative phrasing (`3 days ago`, `5d3h`) is for the human-readable mode only.** It can't
  be sorted, compared, or parsed.

## Reference implementation (Click)

`parse_duration` handles both duration forms. `Duration` is the parameter type for duration
flags. `TimeBound` parses a window bound into a `timedelta` (a duration back from now) or an
aware `datetime`, and `resolve_window` applies one "now" to both bounds.

```python
import re
from datetime import datetime, timedelta, timezone
from typing import Any

import click

_SHORTHAND = re.compile(r"([1-9]\d*)([smhdw])")
_ISO_DURATION = re.compile(
    r"P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?=\d)(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
)
_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_duration(value: str) -> timedelta:
    """Parse 30s, 15m, 12h, 7d, 2w, or an ISO 8601 duration without months or years."""
    if match := _SHORTHAND.fullmatch(value):
        return timedelta(**{_UNITS[match[2]]: int(match[1])})
    if (match := _ISO_DURATION.fullmatch(value)) and any(match.groupdict().values()):
        delta = timedelta(**{k: int(v) for k, v in match.groupdict().items() if v})
        if not delta:
            raise ValueError(f"{value!r}: a duration must be longer than zero.")
        return delta
    if value.startswith("P"):
        raise ValueError(
            f"{value!r}: ISO 8601 durations here use W, D, and T with H, M, S "
            "(P7D, PT12H). Months and years are not supported."
        )
    raise ValueError(f"{value!r} is not a duration (30s, 15m, 12h, 7d, 2w, P7D, PT1H30M).")


class Duration(click.ParamType):
    """A length of time, for flags such as --expires-in and --timeout."""

    name = "duration"

    def convert(
        self, value: Any, param: click.Parameter | None, ctx: click.Context | None
    ) -> timedelta:
        if isinstance(value, timedelta):
            return value
        try:
            return parse_duration(value)
        except ValueError as exc:
            self.fail(str(exc), param, ctx)


class TimeBound(click.ParamType):
    """A --since or --until value: a duration back from now, or a date or timestamp."""

    name = "time"

    def convert(
        self, value: Any, param: click.Parameter | None, ctx: click.Context | None
    ) -> datetime | timedelta:
        if isinstance(value, datetime | timedelta):
            return value
        try:
            return parse_duration(value)
        except ValueError as exc:
            if value.startswith("P"):
                self.fail(str(exc), param, ctx)
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            self.fail(
                f"{value!r} is not a duration (7d, 12h, P7D) or a date or timestamp "
                "(2026-11-24, 2026-11-24T05:00:00Z).",
                param,
                ctx,
            )
        return parsed if parsed.tzinfo else parsed.astimezone()


def resolve_window(
    since: datetime | timedelta | None,
    until: datetime | timedelta | None,
    *,
    now: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Turn --since and --until into absolute UTC bounds for ``since <= t < until``."""
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    start, end = (
        None if b is None else (now - b if isinstance(b, timedelta) else b).astimezone(timezone.utc)
        for b in (since, until)
    )
    if start and end and start >= end:
        raise click.UsageError("--since must be earlier than --until.")
    return start, end
```

A window command declares both bounds and resolves them once:

```python
@cli.command("list")
@click.option(
    "--since",
    type=TimeBound(),
    help="Only items at or after this time: 7d, P7D, 2026-11-24, or 2026-11-24T05:00:00Z.",
)
@click.option("--until", type=TimeBound(), help="Only items before this time. Same forms as --since.")
def list_items(since: datetime | timedelta | None, until: datetime | timedelta | None) -> None:
    """List items.

    \b
    Examples:
      tool list --since 7d
      tool list --since 2026-11-24 --until 2026-11-25 | jq -r .id
    """
    start, end = resolve_window(since, until)
    ...
```

A duration flag names what it measures and turns a forward length into an absolute time:

```python
@cli.command("create")
@click.argument("subject")
@click.option(
    "--expires-in",
    type=Duration(),
    default="30d",
    show_default=True,
    help="Token lifetime: 12h, 30d, P30D.",
)
def create_token(subject: str, expires_in: timedelta) -> None:
    """Create a token for SUBJECT.

    \b
    Examples:
      tool token create jdoe --expires-in 7d
    """
    expires_at = datetime.now(timezone.utc).replace(microsecond=0) + expires_in
    ...
```

`datetime.fromisoformat` accepts RFC 3339, including the `Z` suffix, from Python 3.11. The
standard library has no ISO 8601 duration parser, which is why the regex above handles the
subset this rule allows.

## Tests

- Assert `7d`, `P7D`, and `PT168H` parse to the same duration, and with a fixed `now`,
  resolve to the same `--since` bound.
- Assert that a date without an offset resolves to local midnight, and that an RFC 3339
  value keeps its instant.
- Assert exit `2` for `P1M`, `7D`, `7`, `1.5h`, `0d`, `yesterday`, and `--since` not earlier
  than `--until`; and for a timestamp passed to a duration flag.
- Assert that JSON output carries timestamps ending in `Z` and durations as integer
  `_seconds` keys.

## Existing tools

Apply this rule to a CLI when you touch its time handling; do not rewrite every tool at once.
A `--days N` window drops it for `--since Nd`, a date-only `--since` widens to the forms
above, a `--days N` lifetime becomes `--expires-in Nd`, and a bare-number `--timeout 30`
becomes `--timeout 30s`.

## Sources

- [ISO 8601](https://www.iso.org/iso-8601-date-and-time-format.html): durations (`PnW`,
  `PnDTnHnMnS`) and time intervals.
- [RFC 3339](https://www.rfc-editor.org/rfc/rfc3339): Internet timestamps with a required
  offset, and the duration grammar in Appendix A.
- [JSON Schema](https://json-schema.org/understanding-json-schema/reference/string#dates-and-times):
  `"format": "date-time"` and `"format": "duration"`.
- [Google AIP-142](https://google.aip.dev/142): durations as a duration type, or integers
  with the unit in the field name.
- [RFC 9110](https://www.rfc-editor.org/rfc/rfc9110#field.retry-after): `Retry-After` as
  integer seconds.
- [Prometheus querying basics](https://prometheus.io/docs/prometheus/latest/querying/basics/):
  the `ms`, `s`, `m`, `h`, `d`, `w`, `y` shorthand, with fixed-length days.
- [`docker container logs`](https://docs.docker.com/reference/cli/docker/container/logs/):
  one `--since` flag for a duration or a timestamp, local time without an offset.
- [`kubectl logs`](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_logs/):
  `--since` for a duration and `--since-time` for an RFC 3339 timestamp.
- [`kubectl create token`](https://kubernetes.io/docs/reference/kubectl/generated/kubectl_create/kubectl_create_token/):
  `--duration` for a token lifetime, named for what it measures with the unit in the value.
