# ess-service-now

Read and update ServiceNow records through a signed-in browser session, with no OAuth client or API user.

```python
from ess_service_now import ServiceNowSession, extract_record_links

links = extract_record_links(email_text, table="cmdb_ci_business_app")

with ServiceNowSession("example.service-now.com", headed=True) as sn:
    for link in links:
        app = sn.table_get("cmdb_ci_business_app", link.sys_id, fields=["name", "number"])
        print(app["name"]["display_value"])

    with sn.open_form("cmdb_ci_business_app", links[0].sys_id) as form:
        form.set_value("short_description", "Updated")
        form.save()
```

## Installation

Inside this uv workspace, add it to a member:

```bash
uv add ess-service-now
```

It drives your installed Google Chrome through [ess-browser](../ess-browser/). Do not run `playwright install`.

## Usage

### Sign in

`ServiceNowSession` opens the instance root with a persistent Chrome profile (default `~/.ess-service-now/browser-profile`). If ServiceNow redirects to SSO:

- `headed=True` shows the window and waits up to five minutes for you to finish SSO and Duo.
- Headless waits 30 seconds for a silent SSO redirect, then raises `AuthenticationError` asking for `--headed`.

Pass your identity provider's hosts in `extra_auth_domains` so their login pages count as SSO redirects.

### Read records

`table_get` and `table_query` call the [Table API](https://www.servicenow.com/docs/bundle/zurich-api-reference/page/integrate/inbound-rest/concept/c_TableAPI.html) from inside the page, authorized by the session cookies and the `g_ck` token. They return the JSON `result`. With the default `display_value="all"`, each field is `{"value": ..., "display_value": ...}`.

Errors map to `AuthenticationError` (401/403), `RecordNotFoundError` (404), and `APIError` (anything else).

### Edit through the classic form

ACLs often allow edits on the form that the Table API refuses. `open_form(table, sys_id, view=...)` opens the record in a new tab and returns a `ClassicForm` that drives `g_form`:

| Method | Does |
|---|---|
| `get_value`, `display_of`, `display_list_of` | Read stored or displayed values |
| `is_read_only`, `has_field`, `action_ids` | Inspect what the form allows |
| `current_user()` | Signed-in user's `sys_id`, `user_name`, `name` |
| `set_value` | Change a field and confirm it took |
| `wait_for_date(name, "YYYY-MM-DD")` | Wait for a client script's asynchronous update to a date field before saving |
| `click_action(id)` | Click a UI action button and wait for the reload |
| `save()` | Check mandatory fields, click Save (`sysverb_update_and_stay`), and fail on blocked saves or error messages |

Client-script dialogs are dismissed and kept in `form.dialog_messages`; a blocked save raises `FormError` with their text.

### Find record links in text

`extract_record_links(text, table=None)` accepts plain text, Markdown, HTML, or raw email source and returns `RecordLink` objects (`sys_id`, `table`, `instance`, `url`, `label`, `trailing_text`). It understands:

- Outlook plain text: `Label<https://...>`
- Markdown: `[Label](https://...)`
- HTML anchors, with table cells read as tab-separated columns
- Bare URLs, `nav_to.do?uri=` wrappers, `/now/nav/ui/classic/params/target/` links, and workspace `/record/<table>/<sys_id>` links

`parse_record_ref` parses a single URL or bare sys_id.
