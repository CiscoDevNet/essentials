---
description: >-
  When editing or creating markdown with OKF YAML frontmatter (type, generated,
  tags, etc.), consult Context7 for the latest Open Knowledge Format spec before
  guessing.
applyTo: "**/*.md"
---

Use the Context7 MCP for the Open Knowledge Format (OKF) spec. This rule pins no
version: follow the version the spec declares. Do not call an `okf-spec`
server; none is defined in this repo.

1. Call `query-docs` with library id `/open-knowledge-format/open-knowledge-format`
   and no `version`, so Context7 serves the latest it has indexed. Keep each
   query to one frontmatter concept (`type`, `title`, `description`, `tags`,
   `generated`). Do not use `/googlecloudplatform/open-knowledge-format`; that
   repository is deprecated and stops at v0.2.
2. Check the spec version Context7 returns (`**Version X.Y**`, or "This
   document specifies OKF version"). If the result says the repository is
   deprecated or has moved, or if Context7 has no match, fetch `SPEC.md` from
   the default branch with a web-fetch tool or `curl -fsSL`:
   `https://raw.githubusercontent.com/open-knowledge-format/open-knowledge-format/main/SPEC.md`
   If that file announces a move too, follow it to the new location.
3. Say which OKF version you relied on.

`type` is the only required key. Consumers must accept unknown types and
preserve unknown keys.
