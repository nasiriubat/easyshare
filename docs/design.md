# Easy Share — Product Requirements Document

**Version:** 1.0 specification | **Status:** implementation baseline | **License:** MIT  
**Product:** Easy Share (working name; availability not verified)  
**UI direction:** Professional neutral, responsive, accessible  
**Installation:** Docker Compose and manual Python installation  
**Audience:** AI coding agents, maintainers, reviewers and self-hosting administrators

## 1. Product and purpose

Easy Share is an open source, self-hosted platform for publishing static HTML applications, static websites and documents with configurable access control. It combines the convenience of static hosting with identity-based sharing, without requiring recipient accounts or mandatory cloud services.

The motivating problem is accidental exposure of confidential artifacts through public hosting. A secret-looking URL is not authentication. Easy Share must make the actual exposure of every artifact apparent and make accidental public publication difficult.

### Goals

- Upload, protect, share and track content through a simple browser workflow.
- Render arbitrary **static client-side** HTML, including dashboards, games, reports, presentations and prototypes, subject to documented browser isolation restrictions.
- Support public, PIN, email OTP and combined access modes, multiple independent links, per-link viewer settings and access logs.
- Run on a modest single server using SQLite and local storage. SMTP is optional.
- Provide a modern admin UI, a minimal recipient UI, English and Finnish localization, configurable branding, REST and MCP interfaces.
- Ship a complete MIT-licensed repository with repeatable installation, migration, backup and security verification instructions.

### Non-goals

No SaaS tenancy, billing, public user registration, AI generation, collaborative editing, server-side execution of uploaded code, synchronization clients, arbitrary executable uploads, DRM or guaranteed screenshot/recording prevention. No mandatory Redis, Node server, external object storage or external identity provider. Static apps needing unrestricted network access, service workers, persistent origin storage or server-side APIs are not guaranteed compatible.

### Success measures

A new publisher can upload a single HTML file and create a protected link without documentation in a usability test; target under 90 seconds excluding OTP delivery. A recipient can access a link without registration. All authorization/security acceptance cases pass. A fresh install with no SMTP can create public and PIN shares. A backup can be restored to a fresh install and preserve intended data and permissions. These are targets, not measured results.

## 2. Scope and release policy

All requirements in this document belong to the initial product scope, delivered incrementally behind tested milestones. Do not silently drop features to meet a milestone. A production release requires security review, not merely a working demo. Use synthetic data until hosting, mail processing and institutional requirements are approved.

Normative terms: MUST = release requirement; SHOULD = preferred behavior unless documented otherwise. Defaults below resolve earlier discussion; operators may change them only within security constraints. Decisions include: single workspace; predefined roles; fixed version as default; public publishing enabled for standalone installs but disabled by policy if desired; private uploads; no public indexing or directory by default; nested organizational folders capped at five levels; 30-day trash retention; 90-day audit retention; no custom passwords in v1 (generated PINs only); no global cross-resource command palette (file and share searches suffice).

## 3. Actors and authorization

| Capability | Owner | Admin | Publisher |
|---|---|---|---|
| Own files, folders, tags, shares, versions, logs | Yes | Yes | Yes |
| Manage other users' files/shares/folders/logs | Yes | Yes | No |
| Create, edit, suspend, reset publisher accounts | Yes | Yes | No |
| Manage administrators or ownership | Yes | No | No |
| Branding, locales, email templates, sharing presets | Yes | Yes | No |
| SMTP secrets, security policy, backups, system configuration | Yes | No | No |
| Create/revoke own scoped API tokens | Yes | Yes | Yes |
| View deployment diagnostics | Yes | Yes | No |

Recipients are not workspace users. They have only a scoped viewer session or anonymous public access. Owner is the unique protected bootstrap role; explicit ownership transfer requires fresh authentication and TOTP if enabled; cannot suspend/delete the last active owner. Admins cannot change their own role or elevate anyone. Publishers cannot assign ownership or bypass global policy. Folder membership never grants access by itself; only an explicit folder link (FR-09) does. All checks occur server side, including API, MCP, search, exports, counts, thumbnails and bulk operations. Suspended accounts lose sessions and API access immediately; existing shares remain active unless explicitly revoked (suspension UI offers revoke-all and ownership transfer). Preserve actor IDs in audits; deactivation is preferred over physical account deletion. Account deletion, if offered, requires ownership reassignment and anonymization according to retention policy.

## 4. Core workflows

### 4.1 Installation and first use

Operator creates owner using an interactive CLI command (no default password, no public setup wizard). Configure main and content origins, TLS, data directory and secret keys. Launch; run diagnostics; optionally configure SMTP. Log in, upload sample artifact, preview privately, publish version and create share. No recipient registration.

### 4.2 Upload and publish

Create new menu: Upload files (multiple), Upload website (ZIP), Paste HTML, New folder. Drag/drop and file picker; validate independently, display progress and per-file errors. Choose optional name, description, folder, tags. Upload creates private draft version; first version may be published internally with explicit Publish action, but no external link exists until share creation. Show preview readiness and incompatibility warnings. Batch operations use explicit selection, confirmation and per-item results; no silent partial success. Store immutable originals and derived previews. File replacement creates a new draft version, never overwrites original bytes. Publish atomically switches current published version. Rollback selects a previous immutable version as current and logs event.

### 4.3 Create share

Open file > Share links > Create share. Name link; select access mode; supply recipients/PIN type as appropriate; select viewing mode, expiration and optional invitation. Advanced settings: schedule start, fixed/latest version, custom slug, watermark, focus/fullscreen, direct viewing and first access notification. Show effective access and warning before commit. Generate credentials server-side. On success show copy URL, QR download, invitation status and one-time PIN reveal/copy. If delivery fails, link remains created but invitation marked failed with retry action. Default manual sharing; never send PIN with link by default. Share creation uses a published version only. If SMTP unavailable, disable OTP modes and email delivery, with explicit explanation; never downgrade authentication automatically.

### 4.4 Recipient

Open share URL. Validate state, schedule, expiry and policy. Public opens immediately; protected shows generic branded gate without confidential title, filename, thumbnails or recipient list. PIN or OTP verification according to policy. For combined mode verify email first then PIN for that same grant. On success create scoped session and show content or download page. If expired/revoked show neutral unavailable message. Language selection independent of authentication. Access log reflects actual authorization, not claimed identity. Viewer can exit focus/fullscreen with obvious control or Escape.

### 4.5 Revoke, replace, recover

Owner/admin or file owner may revoke a recipient, rotate credential, revoke link, regenerate URL, suspend file or move to trash. All related authorization grants must be invalidated on subsequent requests as appropriate. Restore from trash does not reactivate old links automatically. Fixed links retain their version; latest links follow published pointer. Before publishing a new version, show affected links and require fresh explicit public confirmation if any active or scheduled public latest link would expose it. Fixed public links remain public for the old version. Previously downloaded or cached copies outside Easy Share cannot be recalled.

## 5. Functional requirements

### FR-01 Files and organization

- Formats: HTML/HTM, ZIP static sites, PDF, DOCX, PNG, JPEG, WebP, GIF (documented image size/pixel limits). Reject SVG standalone in v1 unless safely rasterized; SVG inside isolated HTML is allowed. No executable server files. Validate type with extension plus content inspection; HTML classification is not malware detection.
- ZIP: choose entry page (default root index.html); support nested static assets, relative links and multiple HTML pages. Display missing entry point errors. No server execution or automatic dependency installation. Root-relative paths, SPA rewrites, fetch and external resources may be unsupported under strict isolation; document compatibility. Never silently rewrite external URLs to server proxy.
- Upload/paste source, single/bulk upload, replace, metadata edit, search by name/description/tag, visibility chips beneath search (All files, Public, Protected, Private), filter by folder/tag, sort by name/modified/views, list/grid toggle persisted per user, paginated results, favorites per user.
- Folder CRUD, nesting max depth five, prevent cycles, move files, delete empty folder or explicit move-contents action; never cascade-delete content implicitly. Folder and tag ownership scoped to publisher or managed by admin. Tag CRUD with normalized uniqueness per owner; multiple tags per artifact.
- Bulk move/tag/trash/revoke shares with authorization per item. Trash, restore, purge; default 30 days. Purge only when no retained references and according to backup retention; clearly distinguish logical deletion from physical removal.
- Version list, upload draft, private preview, publish, rollback, immutable checksum, version number, author and timestamp. Never delete version referenced by a live/fixed share without revoking reference first. Derived preview status: pending, ready, failed, unsupported.

### FR-02 Share links and access

- Multiple named links per artifact; random URL identifiers with at least 128 bits entropy. Optional unique custom slug with reserved-word validation, normalized case and collision protection; custom slugs are not secrets. URL rotation invalidates old slug/token and viewer sessions. No automatic redirect from revoked URLs.
- Modes: public (anonymous), common PIN, individual PIN, email OTP, email OTP + common/individual PIN. Private means no effective active link, not an anonymous URL mode. Scheduled links not active until start. Effective file exposure: Public if any active public link; Protected if any active protected link and none public; Private otherwise. Show scheduled-public and suspended states separately. Public exposure applies to the exposed version; never imply another protected link makes it private.
- Public allowed only if global policy permits and file is not marked restricted. Explicit warning/confirmation on creation or mode change, through UI/API/MCP. Marking file restricted requires revoke of all public links (including scheduled) atomically or fail. Global disable immediately blocks existing public links and requires explicit reactivation after re-enable.
- Recipient lists: paste comma/newline separated emails, trim and validate, normalize domain and use documented case-insensitive comparison policy; no provider-specific dot/plus collapsing. Reject duplicate normalized entries. Individual PIN mode uses email labels or named recipient grants; recipient enters assigned PIN, optionally email label to disambiguate, never considered verified without OTP. PIN uniqueness within a share, independent revocation; shared PIN has no individual attribution or revocation; rotate shared PIN to revoke its holders. Combined mode binds OTP and PIN to same grant. No unrestricted email verification mode: allowed list mandatory.
- Set start/expiry UTC, display configured timezone, validate start < expiry. Default immediate start, 30 days expiry, fixed current published version. Never option explicit. Link and recipient expiry independently supported; effective earliest expiry. File suspend blocks every link. Individual revoke, link revoke, rotate PIN, rotate URL, expire, duplicate configuration with newly generated secrets, preset CRUD. No reuse of OTP/session/PIN/token values.
- QR code generated locally from share URL; no third-party QR service; PNG/SVG download of trusted generated image. Never encode PIN or OTP. Optional invitation to authorized recipients or explicitly supplied public/shared-PIN invite addresses; invitations do not add authorization implicitly. For protected content, default generic title, no document bytes or PIN. First successful access notification once per verified grant or once per share for anonymous/shared PIN; deduplicate transactionally; optional sender opt-in.

### FR-09 Folder links

- A folder link is a share link whose target is a folder instead of a single artifact. It uses the same access modes, recipients, PIN/OTP rules, schedule, expiry, viewing mode, watermark, rotation and revocation as FR-02. Revoking the link, a recipient or the PIN removes access to every file reached through it on the next request.
- After authorization the recipient sees a minimal branded index of the folder: name, type, size and updated date of each listed file, and opens each one in the standard viewer or download page. No folder or file names are shown before authorization.
- Listed files: direct children of the folder only (subfolders are not included in v1), not trashed, not suspended, with a published version. Folder links always serve the current published version; drafts never appear.
- Membership is evaluated on every request. A file moved out of the folder, trashed or suspended disappears immediately; a file moved in or first published becomes visible. Because this is implicit exposure, the UI MUST show a "shared folder" badge on the folder and warn, naming the active links, before upload into, move into or publish inside a folder with active or scheduled folder links.
- Public folder links follow the public policy of FR-02: explicit confirmation, `shares:public` scope and global policy. Files marked restricted never appear in a public folder link. Moving or publishing a file into a folder with an active or scheduled public folder link requires the same explicit public confirmation as publishing to a public latest link.
- Effective exposure of a file includes folder links that list it. File detail shows folder links that reach the file, read-only, with a link to manage them on the folder.
- Deleting a folder requires its folder links to be revoked first. Activity events record both the folder link and the artifact opened. Open counts are per file; the folder index view is a separate event.
- Only the folder owner (or Owner/Admin) may create folder links. A folder link never grants access to files of another owner placed in the folder unless the creator may share them.

### FR-10 API documentation page

- The sidebar has an **API** entry for every signed-in role. It shows the REST reference rendered from the repository's OpenAPI document with a locally bundled Swagger UI (no CDN, no external requests), the user's token management, and a **Download** control for the OpenAPI document as JSON and YAML.
- The page and the downloads require an authenticated workspace session. "Try it out" uses a token the user pastes for that page only; it is never stored, logged or prefilled, and session cookies are never accepted by the API.
- The served document is the same file used for contract tests, so the page cannot drift from the implementation.

### FR-03 Viewer and protection

- Viewing modes mutually exclusive: preview only, preview and original download, download only. At least one capability required. Preview only hides official original download and denies download endpoint, but delivered content may be saved by viewers. Download only returns attachment; no rendered HTML. PDF.js locally bundled; DOCX converted to PDF in isolated worker; images inline safe formats; HTML inside isolated sandbox. Conversion failure never silently grants original download; show unavailable and notify publisher.
- Standard viewer: narrow toolbar (brand, title after authorization, download if permitted, focus/fullscreen, language, exit). Focus hides surrounding UI, fills viewport. Fullscreen uses browser Fullscreen API on trusted wrapper containing content and watermark; fallback to focus if unsupported. Direct HTML viewing means default focus layout, not bypassing authentication or opening unsandboxed content. Uploaded content provides its own navigation and scroll; avoid forced slide assumptions.
- Watermark: per-share on/off, inherit global or override text/logo/opacity/rotation/layout; show verified email only after verification, assigned label clearly unverified for individual PIN, anonymous short session reference for public/common PIN, optional timestamp. Trusted wrapper overlay with pointer-events none; keep visible in fullscreen; do not inject secrets into uploaded content. For downloads, original remains original, watermark not guaranteed; UI warns. No screenshot-proof claims; copy/right-click deterrence optional and off by default, must not break keyboard accessibility or interactive apps. Watermark can be removed by skilled users.
- Preview as recipient: simulate gate/viewer settings with dummy data; separately allow actual link testing through real authorization. Never issue real recipient credential or falsely log a simulated view. Admin preview uses same content isolation and explicit admin authorization.

### FR-04 Activity, notifications and audit

Record append-only application events with timestamp UTC, actor type/id, share, artifact, version, session pseudonym, auth method, result/reason code, request correlation ID; optional privacy-reviewed IP/user agent collection disabled by default. Events: link landing, OTP requested/sent/failed, auth success/failure, PIN accepted, authorized viewer open, download request/served, share/recipient created/edited/revoked, URL/PIN rotation, version publication, account/role/config changes, backup/restore, API/MCP actions. Never record raw secrets, full tokens, OTP or PIN, SMTP credentials or request bodies. Redact sensitive routes in proxy/access logs. Do not label anonymous or assigned PIN activity as verified. Open count = authorized primary viewer/document response, not asset requests, not proof of reading. Download count = authorized download response initiated, not proof of completion. Unique viewers = verified emails or distinct anonymous sessions, labeled separately. Public sessions use random pseudonyms; no invasive fingerprinting. File/share/global activity filters by time, event, result, actor (authorized), link, version; paginate; CSV export with formula injection protection; audit export itself logged. Essential audit cannot be disabled; optional aggregate analytics can be disabled. Retention default 90 days; configurable within policy; maintenance removes expired data safely. No external telemetry.

### FR-05 Users and administration

User CRUD, name/email/role/status, invitation or owner-created account, secure password setup, reset, change password, suspend/reactivate, session revoke, last login. No public registration. Without SMTP, owner creates one-time setup/reset token and shares securely or uses CLI recovery; never display existing passwords. Owner can enforce TOTP for admins/publishers; TOTP enrollment with password reauth, recovery codes shown once, hashed storage and single use; owner CLI recovery with filesystem access documented. Password change/reset invalidates other sessions and optionally tokens (reset invalidates all tokens). Profile language/theme and sign out. No arbitrary permission matrix editor.

### FR-06 Configuration and localization

Settings tabs: General; Branding; Watermarks; Email & SMTP; Email Templates; Sharing defaults; Security; Languages; Storage & backups; Integrations; System. General site/organization name, canonical URL (deployment controlled), timezone, contact email. Branding logo/favicon (safe raster assets), accent color validated, light/dark/system theme, footer. Preview recipient branding. Watermark settings as FR-03. Security global policy, session lifetimes, TOTP enforcement, public enable, retention, limits, diagnostics. SMTP host/port, TLS implicit (465) or STARTTLS (587), username, encrypted secret, sender email/name, enabled status, test email with result; no plaintext credential redisplay. Env config takes precedence and is read-only in UI. Credentials absent disables email-dependent new share operations; existing protected shares fail closed if re-verification cannot occur. Only Owner can configure SMTP; restrict host to operator allowlist or approved destinations, block unsafe network targets in managed deployments; verify TLS certificates, bound timeouts, redact errors. Never send actual artifact content.

English (`en`) and Finnish (`fi`) complete at release, including email templates, client errors, accessibility labels and admin UI. JSON flat key/value locale dictionaries, persistent overrides outside app image. Add locale with validated BCP 47-like code, display name, direction (LTR/RTL), enable/disable, default, search keys/missing values, edit existing values, add custom keys (only used when referenced), import/export JSON, reset bundled defaults. Validate size, keys, placeholders and string-only values; prevent path traversal and HTML injection; atomic writes; English cannot be disabled; fallback selected locale > English. Per-user preference, recipient cookie/browser locale fallback; explicit switch. Uploaded content not translated. Dates stored UTC, display locale/timezone; locale editor shows completeness and new keys after upgrades.

### FR-07 Editable email templates

Templates: share invitation, verification code, password reset, account invitation, first access, optional access revoked. Per-language subject/body/button text, branding wrapper, preview with sample data, send test to authorized admin address, save and reset; fallback English. Plain text plus generated HTML using escaped text and fixed wrapper. Allowlisted placeholder substitution only, not Jinja evaluation or arbitrary HTML; reject unknown variables and missing mandatory variables/actions. Validate header fields against CR/LF injection, escape URL/text contexts, use canonical configured origin not request Host. OTP template requires otp_code and expiry; invitations require share URL action; reset/invite requires relevant one-time URL action. Variables per template: site_name, sender_name, expiry_date, access_instructions, share_url (invitation); otp_code, otp_expiry (OTP); reset_link; activation_link; first_access_time and verified/anonymous label (notification). Confidential title excluded by default. Test previews use dummy secrets. Track delivery status, retry bounded and idempotent where possible; SMTP acceptance is not proof of inbox delivery.

### FR-08 Diagnostics and backups

Overview shows real diagnostics: configured HTTPS/origins, private storage permissions, isolation configuration and probe, SMTP test status (optional), TOTP coverage, DB integrity, free disk, last successful backup, worker availability, version. Distinguish pass/warn/fail/unknown; not a security certification. Fail closed for unsafe HTML origin configuration. Owner backup/restore via CLI and dashboard backup job/status; restore CLI offline with explicit confirmation; backup export only Owner, fresh reauth, encrypted archive or protected operator destination. Include SQLite consistent online backup, immutable file blobs, locales, branding, settings and required secret-key recovery instructions. No secrets in unencrypted downloadable archive. Verify manifest checksums; coordinate write lock/snapshot to align DB and storage; test restore on fresh instance. Recovery plan documents credential/session invalidation and public share policy review. No telemetry or automatic outbound update checks by default.

## 6. UI specification

Professional neutral design: off-white/light gray background, graphite text, muted slate/teal accent configurable, subtle 1px borders, restrained shadows, no decorative gradients. Dark theme equivalent. Use locally bundled Bootstrap 5, custom CSS variables, Lucide icons, system font stack; no CDN dependency. Target WCAG 2.2 AA as design goal; keyboard navigation, visible focus, semantic labels, error summaries, contrast, reduced motion, responsive layout down to 320px. Desktop sidebar ~220px collapsible, mobile drawer. Do not render huge statistics panels on Files.

### Navigation

```
[Logo] Easy Share                  [language] [theme] [profile]
[+ Create new]
WORKSPACE
  Overview
  All files (default)
  Favorites
  Share links
  Activity
  API
FOLDERS                         [+]
  Research
  Company
  ...
  Trash
ADMINISTRATION (role gated)
  Users
  Settings
  Help & docs
```

### Screens and interactions

| Screen | Required contents and actions |
|---|---|
| Login | Branding, email/password, TOTP step, recovery/reset, language; generic auth errors |
| Overview | Total files, active links, opens, denied attempts; recent activity, diagnostics; counts scoped to user |
| All files / folder / favorites | Search first, directly beneath chips All files/Public/Protected/Private with counts, tag and sort controls, list/grid toggle, selection toolbar, row/card icon or safe thumbnail, name, type, size, effective exposure, share count, views, updated date, favorite, contextual actions |
| Upload | Drop zone/file picker, paste HTML editor, website entry page selection, name/folder/tags, progress, validation, private notice, per-file status |
| File detail | Overview, Share links, Versions, Activity, Settings tabs; preview, metadata, ownership, restriction, suspend, trash, restore; no share settings duplicated at file level |
| Share links | Global table of actual individual links with label, artifact/version, mode, state, expiry, recipients count, opens, copy/QR/edit/duplicate/revoke; search and state filters |
| Create/edit share | Basic access, recipient and viewing controls; advanced collapsed; explicit public warning, expiry, invitations, fixed/latest, slug, watermark, notification; success with link/QR and one-time PINs |
| Folder link index (recipient) | After authorization only: folder name, list of files with type/size/updated, open or download per viewing mode; empty state; no admin navigation |
| API | Swagger UI reference from bundled OpenAPI document, download JSON/YAML, API token list/create/revoke with one-time reveal |
| Activity | Filterable table, CSV export, clear verified/unverified distinction, time range and pagination |
| Users | Search, role/status filter, add/edit/suspend/reset/session revoke, last login; role gates |
| Settings | Tabs listed in FR-06, inline validation, unsaved changes warning, save confirmations, secret masking |
| Trash | Deleted date, expiration, restore/purge, warning that restored shares stay inactive |
| Recipient gate | Centered branded card, language, PIN or email/OTP steps, resend cooldown, generic unavailable/errors; no protected metadata before authentication |
| Recipient viewer | Responsive wrapper, allowed controls, focus/fullscreen, watermark, download-only file card; no admin navigation |

Use progressive disclosure: basic upload/share controls first; advanced options collapsed. Destructive and public actions require confirmation; bulk actions show affected count. Provide empty, loading, error, success, expired, disabled SMTP and conversion pending states. Use POST/redirect/GET for form success; CSRF for state changes. No fake live UI controls. Toasts supplementary to accessible inline feedback. Public visibility must be visible in both list and grid and file header. Avoid exposing original HTML in thumbnails; use static type icon unless preview generated safely.

## 7. Technical architecture

Python Flask application factory, blueprints, Jinja templates, vanilla JS, Bootstrap/Lucide local assets. SQLAlchemy + Alembic migrations; SQLite WAL, foreign_keys ON, busy_timeout, short transactions, single-host persistent local disk (not network filesystem). Gunicorn behind Caddy or equivalent TLS reverse proxy. Separate content serving service/origin boundary using shared authorization service and private storage, not general public static mount. Isolated conversion worker with resource caps and no network. Durable SQLite outbox/job table and one worker process for conversion, mail, retention and backup; no Redis. MCP optional process using same REST service or shared service layer; no direct privileged storage access.

```
Admin/recipient browser -> TLS gateway -> Flask trusted UI/API
                                      -> isolated content gateway
Flask services -> SQLite + private immutable storage
Worker -> restricted converter / SMTP / maintenance
MCP client -> scoped REST API -> same policy/service layer
```

Modules: auth, users, policy, artifacts, versions, storage, shares, viewer, content, audit, mail, jobs, settings, locales, api, mcp, diagnostics. Routes thin; services enforce permissions and transactions; repositories handle persistence. No `render_template_string` on uploaded source or edited text. No raw HTML injected into trusted DOM. Typed config and startup validation. API and MCP use identical policy evaluator as UI. Use UTC server clock; injectable clock in tests.

## 8. Security architecture and threat model

### 8.1 Threats and trust boundaries

Threat actors: anonymous visitor guessing URLs/PINs; unauthorized recipient forwarding links; malicious uploader crafting scripts/ZIPs/documents; compromised publisher; stolen token/session; external resource tracking; mistaken admin publication; malicious locale/template/config input; storage/backup exposure; API agent misconfiguration. Trust only verified server-side identity and policy, not browser claims. Host operator/root can read data; no claim of end-to-end encryption or protection against privileged host. Recipient with authorized access can copy delivered data. Email OTP proves mailbox access, not real-world identity. SMTP/mailbox operator sees recipient and code; PIN proves possession only. No reliance on obscurity, robots.txt, disabled right-click or hidden buttons.

### 8.2 HTML isolation contract (release blocker)

- Use two distinct sites (prefer distinct registrable domains, e.g. app.example.org and content.example.net); no shared cookies or credentialed CORS. Trusted app cookies host-only Secure, HttpOnly, SameSite=Lax/Strict; never delivered to content site. Do not support arbitrary HTML preview when secure origin unavailable; allow authorized attachment-only mode or reject. Manual/Docker setup must document DNS/TLS for both sites. Local development explicit loopback-only mode with synthetic data.
- Embed content in trusted wrapper iframe with `sandbox="allow-scripts"` only for baseline. Do not add allow-same-origin, allow-forms, allow-popups, allow-top-navigation, allow-downloads or fullscreen delegation to untrusted frame. Wrapper owns fullscreen. Opaque frame origin prevents shared storage and same-origin reads. Also apply CSP sandbox at content response so direct navigation cannot drop restrictions. Never serve active content on trusted UI origin.
- Content CSP baseline: `default-src 'none'; script-src 'unsafe-inline' [content-host]; style-src 'unsafe-inline' [content-host]; img-src [content-host] data: blob:; font-src [content-host] data:; media-src [content-host] blob:; connect-src 'none'; object-src 'none'; frame-src 'none'; worker-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors [trusted-app-origin]; sandbox allow-scripts`. Replace bracketed values with exact validated HTTPS origins. Add `Referrer-Policy: no-referrer`, `X-Content-Type-Options: nosniff`, restrictive Permissions-Policy, no-store. No unsafe-eval by default. Scripts/styles from same content host only through authorized bundle routes. Test actual browser behavior; opaque origin may affect fonts/module scripts/fetch; baseline only promises compatible classic scripts, CSS, images and relative assets. Do not relax sandbox to fix compatibility. No arbitrary external allowlists in initial release.
- CSP does not reliably block every outbound navigation or side channel (e.g. frame self-navigation). Do not promise complete exfiltration prevention for hostile HTML. UI must disclose residual risk; only trusted publishers should upload executable content; for highly sensitive artifacts use inert PDF/image or attachment mode per policy. Implement frame navigation detection as best effort, not a guarantee. Never proxy arbitrary external URLs. No server-side rendering of untrusted HTML with unrestricted network. Security review must assess residual risk before deployment.
- Content delivery design: trusted app issues short-lived, high-entropy opaque content lease bound server-side to viewer/admin session, share, artifact version, allowed path namespace and purpose. Lease in URL path for relative static assets, not an admin cookie; store only digest; no third-party requests/referrers/logging; expiry default 5 minutes, renewal via trusted wrapper when authorized. Each GET/HEAD/range and each asset rechecks current grant, link/file state, schedule, session, version and lease scope. Lease is a bearer capability during lifetime; copying it may allow access until expiry/revocation. Never describe as identity-bound at content origin unless additional proof is implemented. No publicly accessible originals or object store URLs. Deny path traversal and cross-version requests. Consider one isolated content host per artifact as defense in depth, but opaque sandbox is mandatory in baseline. For long-running pages renew by wrapper refresh with warning if necessary; no unbounded leases. Public content uses same isolation; anonymous session for audit, no claim of confidentiality.
- Trusted wrapper CSP disallows untrusted scripts, allows frame only from configured content origin, local assets, no inline untrusted input. Validate any postMessage source, schema and nonce; baseline needs no frame-to-parent privileged commands. No secrets sent to frame via messages. Content site has no admin endpoints. Test direct content URL, cross-artifact access, script cookie theft, top navigation, popup/form, external fetch/image, sandbox escape attempts and watermark overlay.

### 8.3 Authentication and sessions

Argon2id passwords using maintained library, minimum 12 characters, allow password managers and paste, no arbitrary periodic reset. Use cryptographic random tokens (at least 128 bits; 256 preferred). Server-side session table with hashed opaque cookie token, rotation after login/verification, inactivity and absolute expiry, scope and auth strength. Admin idle 30 min, absolute 12 h; viewer absolute 24 h default, capped by link/recipient expiry. Revocation checks on each request; in-flight responses cannot be recalled. CSRF token for all browser state changes including login/OTP requests, Origin checks where applicable. No state mutations via GET except audit/session creation incidental to viewing; no open redirects.

OTP: six digits generated with `secrets`, five-minute expiry, single use, challenge bound to share, recipient, preauth session and purpose; store keyed HMAC with server secret and unique challenge context; constant-time compare; atomic consume and attempt increment. Resend invalidates prior challenge, cooldown 60s, max five attempts per challenge and additional rolling limits per share/recipient/IP. Generic response for eligible/ineligible email to avoid enumeration; no actual mail to unlisted address. No OTP in logs or durable plaintext job payload; if async mail requires secret use encrypted short-lived payload and purge after delivery. Combined auth intermediate session cannot fetch content until PIN also succeeds.

PIN: generated cryptographically, default eight numeric digits; unique per share for individual grants, no user-chosen weak PINs in v1. Store Argon2id hash plus keyed lookup fingerprint only if needed for individual PIN lookup; constant-time verification, bounded candidates. Reveal once at creation/rotation; do not store reversible PIN. Rate limit by share, source and session with persistent counters; e.g. five failures per five minutes per source/share, global per-share budget configurable; avoid permanent lockout by attacker. No PIN in URL or invitation by default. Security-sensitive settings changes revoke affected sessions and leases; mode change rotates URL optionally and always invalidates grants.

TOTP: standard authenticator, encrypted seed, reject replayed timestep, allow narrow clock skew, hash recovery codes. Admin password reset/account setup token random, hashed, scoped, one use, expiry, invalidation of prior tokens. Fresh auth (within five minutes) for ownership, secrets, backup export, security policy and public policy changes.

### 8.4 Storage, upload and operations

Random internal IDs and immutable paths, no user filename as filesystem path. Data directory mode 0700 or equivalent; no public static mapping; nonroot process, least privilege, secret keys outside DB, file permissions. Stream uploads with max size default 100 MiB, configurable bounded limits; max ZIP entries 2000, uncompressed 500 MiB, ratio threshold 100:1 (document exceptions only under policy), reject symlinks, special files, absolute paths, `..`, duplicate normalized names, case collisions and nested archives. Extract to private staging, verify actual expanded bytes, atomic rename, cleanup failures. Reject suspicious MIME, archive bombs, executable server extensions; do not parse untrusted archives in privileged process. DOCX treated as ZIP internally with conversion resource/time limits; isolated nonroot process/container, no network, read-only input, private temp output, no macros/external links; never use shell interpolation. PDF viewer locally bundled, updates tracked; image decode pixel cap; optional malware scanning integration may quarantine, but do not claim clean without scan. Attachment Content-Disposition safe filename, nosniff. Private/protected and public content no-store by default; no shared CDN caching. Search indexing discouraged via `X-Robots-Tag: noindex, nofollow, noarchive` and robots.txt; not security.

Use HTTPS required for production; HSTS after verified TLS; host allowlist, trusted proxy configuration with explicit hop count, no trust in arbitrary forwarding headers. Rate limits persist across workers; disk quotas and job queue bounds; bounded SMTP/conversion timeouts; no user-controlled shell commands. Encrypt SMTP/TOTP/outbox secrets with authenticated encryption and separate deployment key; rotate with documented procedure. Store API tokens and session tokens as hashes; never log auth headers, URL leases or secret path segments. Backup encryption and off-host access policy operator responsibility. Do not claim SQLite encryption by default; recommend encrypted volume. No secret committed to repo. Dependency pin/lock, vulnerability scans, SBOM, security policy and disclosure process. Audit logs append-only through app but not tamper-proof against host owner. Privacy notice and retention configurable; organization must approve use of personal Gmail for production. No claim of regulatory certification.

## 9. Database schema

Use SQLAlchemy models/Alembic. IDs UUID or random opaque IDs; UTC timestamps ISO/DB datetime consistently; all mutable tables have created_at/updated_at unless noted. Foreign keys ON, indexes and constraints; use soft deletion and restrictive FK semantics for audit history. Never expose sequential IDs as authority. Fields below are minimum; use enums/check constraints and migrations, not runtime schema improvisation.

| Table | Columns (minimum) | Constraints / indexes |
|---|---|---|
| users | id, email_norm, email_display, name, password_hash, role, status, locale, theme, totp_secret_enc, totp_last_step, last_login_at | unique email_norm; role/status check; protected owner invariant |
| recovery_codes | id, user_id, code_hash, used_at | unique hash; user index |
| account_tokens | id, user_id, purpose, token_hash, expires_at, used_at | unique hash; purpose check |
| folders | id, owner_id, parent_id nullable, name, name_norm | unique owner/parent/name (handle NULL root); cycle/depth service check |
| tags | id, owner_id, name, name_norm | unique owner/name_norm |
| artifacts | id, owner_id, folder_id nullable, name, description, kind, current_version_id nullable, restricted_public, suspended_at, trashed_at, purge_after | owner/folder/status indexes; current_version belongs to artifact |
| artifact_tags | artifact_id, tag_id | composite PK; ownership check |
| favorites | user_id, artifact_id | composite PK |
| versions | id, artifact_id, number, uploader_id, original_name, mime, size_bytes, sha256, storage_key, bundle_root, entry_path, state, preview_state, preview_key, published_at | unique artifact/number; storage keys unique; immutable bytes; version ownership |
| shares | id, artifact_id nullable, folder_id nullable, creator_id, label, slug, mode, pin_strategy, shared_pin_hash, version_policy, fixed_version_id, viewing_mode, watermark_json, focus_allowed, fullscreen_allowed, direct_focus, starts_at, expires_at, revoked_at, suspended_at, generation, notify_first, public_confirmed_at | unique slug; artifact/state/expiry indexes; checks for mode/PIN/version/view consistency; exactly one of artifact_id/folder_id; folder links use latest policy |
| recipients | id, share_id, email_norm nullable, email_display nullable, label, pin_hash nullable, pin_lookup_digest nullable, expires_at, revoked_at, generation | unique share/email where not null; unique share/PIN lookup where present; mode checks |
| sessions | id, token_hash, kind, user_id nullable, share_id nullable, recipient_id nullable, auth_method, auth_stage, share_generation, recipient_generation, last_seen_at, expires_at, revoked_at | unique token_hash; scope/expiry indexes; no cross-share use |
| otp_challenges | id, share_id, recipient_id, preauth_session_id, code_digest, attempts, expires_at, consumed_at, delivery_state | indexes scope/expiry; atomic consume |
| content_leases | id, token_hash, session_id, share_id nullable, artifact_id, version_id, purpose, expires_at, revoked_at | unique token_hash; scope and expiry indexes |
| activity_events | id, occurred_at, actor_type, actor_user_id nullable, recipient_id nullable, artifact_id nullable, version_id nullable, share_id nullable, session_ref nullable, event_type, result, reason_code, request_id, metadata_json | indexes time/artifact/share/actor/event; sanitized metadata; append only |
| sharing_presets | id, owner_id nullable, name, config_json | unique owner/name; no credentials/recipient secrets |
| settings | key, value_json or encrypted_value, updated_by, updated_at | key PK; typed allowlist |
| locales | code, display_name, direction, enabled, override_path, updated_by | code PK; validated persistent JSON path |
| email_templates | id, template_type, locale_code, subject, body, button_label, updated_by | unique type/locale; placeholder validation |
| api_tokens | id, user_id, label, token_hash, token_prefix, scopes_json, expires_at, revoked_at, last_used_at | unique hash; user index |
| jobs | id, kind, payload_json or encrypted_payload, state, attempts, run_after, lease_until, last_error_code, dedupe_key | unique dedupe_key where applicable; state/run_after index |
| notifications | id, share_id, recipient_id nullable, event_kind, dedupe_key, delivery_state, job_id | unique dedupe_key |
| rate_limits | bucket_key, window_start, count, expires_at | composite PK; expiry index |
| backups | id, storage_key, manifest_hash, state, created_by, completed_at, size_bytes | state/time index |
| idempotency_keys | user_id, operation, key, request_digest, result_ref, expires_at | composite PK; never store raw credentials in replay response |

Policy invariants: fixed version belongs to same artifact; recipient belongs to share; protected sessions match exact share/recipient and generation; public share cannot coexist with restricted flag; active access requires published version and nontrashed, nonsuspended artifact; latest pointer cannot point at draft; preview-only denies original download route. Apply multi-row invariants in transactions and test races. Store original/preview bytes outside DB; cleanup orphan staging blobs through maintenance. Use migration tests from previous schema; backup before destructive migrations.

## 10. REST API contract

Base `/api/v1`; HTTPS; `Authorization: Bearer <token>` scoped to active user and role. No cookie fallback for API. JSON UTF-8 except multipart uploads, attachment/CSV responses. Token scopes: `files:read`, `files:write`, `versions:publish`, `shares:read`, `shares:write`, `shares:public`, `activity:read`, `files:delete`; scope never grants more than role or ownership. Token creation/revoke UI with one-time secret reveal, default expiry 90 days, owner can enforce maximum; no administrative SMTP/user/backup API in v1. OpenAPI checked into repo, examples and generated contract tests.

| Method | Path | Purpose / scope |
|---|---|---|
| GET | /files | Filter/paginate owned or role-visible artifacts; files:read |
| POST | /files | Multipart file or JSON html source (mutually exclusive); files:write |
| GET/PATCH | /files/{id} | Metadata or edit; files:read/write |
| DELETE | /files/{id} | Trash, not purge; files:delete |
| POST | /files/{id}/restore | Restore inactive shares; files:write |
| POST | /files/{id}/suspend | Suspend all links; shares:write |
| GET/POST | /files/{id}/versions | List/upload draft; files:read/write |
| POST | /files/{id}/versions/{version_id}/publish | Publish/rollback; versions:publish; public confirmation if affected |
| GET/POST | /files/{id}/shares | List/create links; shares:read/write; public scope additionally |
| GET/PATCH | /shares/{id} | Read/edit share; shares:read/write |
| POST | /shares/{id}/duplicate | New link/new credentials; shares:write |
| POST | /shares/{id}/revoke | Revoke share; shares:write |
| POST | /shares/{id}/rotate | Rotate URL or PIN; shares:write |
| GET/POST | /shares/{id}/recipients | List/add recipients; shares:read/write |
| DELETE | /shares/{id}/recipients/{recipient_id} | Revoke recipient; shares:write |
| POST | /shares/{id}/invitations | Queue selected invitations; shares:write |
| GET | /shares/{id}/qr | Local QR image; shares:read |
| GET | /files/{id}/activity | Filtered events or CSV; activity:read |
| GET | /shares/{id}/activity | Filtered events; activity:read |
| GET | /shares | Global scoped link list; shares:read |
| GET/POST | /folders | List/create; files:read/write |
| PATCH/DELETE | /folders/{id} | Rename/move/delete empty; files:write |
| GET/POST | /folders/{id}/shares | List/create folder links; shares:read/write; public scope additionally |
| GET | /openapi.json, /openapi.yaml | OpenAPI document download; any valid token |
| GET/POST | /tags | List/create; files:read/write |
| PATCH/DELETE | /tags/{id} | Rename/remove; files:write |

Example share request:

```json
{
  "label": "Client review",
  "mode": "email_pin",
  "pin_strategy": "individual",
  "recipients": [{"email": "client@example.com"}],
  "version_policy": "fixed",
  "fixed_version_id": "ver_opaque_id",
  "viewing_mode": "preview_only",
  "watermark": {"enabled": true, "inherit": true},
  "focus_allowed": true,
  "fullscreen_allowed": true,
  "direct_focus": false,
  "expires_at": "2027-01-07T08:00:00Z",
  "send_invitations": false,
  "notify_first": false
}
```

Canonical mode enum `public`, `pin`, `email`, `email_pin`; pin_strategy `shared` or `individual` only when applicable. Explicit mode required. Public requires `confirm_public: true`, `shares:public` scope and policy. Publishing to existing public latest shares also requires explicit confirmation. No default automatic invitation, public exposure or publish. Validate unknown fields and cross-field combinations; direct_focus requires preview/focus. Return `201` with ID, canonical share URL, state and one-time generated PINs only on initial authorized response; subsequent reads omit secrets. Idempotency-Key for uploads/share creation/publish/invites; same key/different digest -> 409; replay returns resource reference but never repeats PIN reveal; rotate if lost. Pagination cursor or bounded page/limit default 25 max 100; deterministic order; filters documented. Error envelope `{ "error": { "code": "validation_error", "message": "...", "fields": {}, "request_id": "..." } }`; 400 malformed, 401 missing/invalid auth, 403 role/policy denied, 404 hidden/nonexistent resource, 409 conflict, 413 too large, 422 invalid semantics, 429 limited with Retry-After, 503 unavailable. Never leak protected metadata in errors. Use request IDs, audit and safe log redaction. Optimistic generation/If-Match for concurrent share/settings updates.

### Browser routes (representative)

`/login`, `/admin/files`, `/admin/files/<id>`, `/admin/shares`, `/admin/activity`, `/admin/users`, `/admin/settings/<tab>`, `/s/<slug>` (gate or public viewer), `/s/<slug>/otp/request`, `/s/<slug>/otp/verify`, `/s/<slug>/pin/verify`, `/s/<slug>/view`, `/s/<slug>/download`, `/s/<slug>/lease` (authorized POST), content origin `/c/<lease>/<relative_path>`. All protected routes call centralized policy. No GET endpoint that returns private bytes before verification; protected landing generic. Public links also honor schedule, revocation, restriction and version rules.

## 11. MCP specification

Ship optional Python MCP SDK integration with local stdio transport for initial release; configuration uses `EASYSHARE_URL` and scoped `EASYSHARE_API_TOKEN` via environment/secret store. No default remotely exposed unauthenticated MCP endpoint. If remote transport added later, require documented secure auth, TLS and origin validation. MCP calls REST API, does not directly open SQLite or storage. Tool input schemas strict; outputs structured IDs, URLs and errors; avoid returning raw file bodies/secrets unless explicitly required for creation response. Local path upload allowed only in configured client-side root, never server arbitrary filesystem read; prefer HTML string or bounded base64 payload for portable input; no remote URL fetch (SSRF). Treat tool descriptions/inputs as untrusted; no secret logging. No auto-public action; public confirmation and scopes enforced server-side.

| Tool | Required inputs | Output / behavior |
|---|---|---|
| upload_artifact | filename, bounded content or approved local path | artifact_id, draft version_id, preview state; private |
| upload_html | name, html | same; private draft |
| list_artifacts | optional query, filters, cursor | scoped metadata list |
| get_artifact | artifact_id | metadata, version state, effective visibility |
| create_version | artifact_id, filename/content | draft version_id |
| publish_version | artifact_id, version_id, optional confirm_public | published version; no new share |
| create_share_link | artifact_id, label, explicit mode, relevant recipients/settings | share_id, URL; PINs one-time only, public confirm required |
| list_share_links | optional artifact_id, cursor | scoped link metadata, no secrets |
| update_share_link | share_id, patch, generation | updated policy, no secret echo |
| revoke_share_link | share_id | revoked status |
| get_access_logs | artifact_id or share_id, filters, cursor | scoped events, no raw IP by default |

MCP instructions must tell client to request human confirmation for public publishing and destructive operations; server must enforce explicit public flag independently. Tools use same scopes, rate limits, idempotency and audit actor/source `mcp`. Include example client configuration with dummy token and integration tests against ephemeral server. Do not promise every MCP client supports binary uploads; document supported transport and limits.

## 12. Deployment and configuration

### Repository layout

```text
easyshare/
  easyshare/                 # Flask package, service modules and blueprints
    templates/              # admin, recipient, errors, email wrapper
    static/                 # local CSS, JS, icons, PDF viewer
    locales/                # immutable bundled en.json, fi.json
  migrations/
  mcp_server/
  tests/                    # unit, integration, browser, security, deployment
  docs/
  deploy/                   # Caddy config, service units, worker isolation
  pyproject.toml
  requirements.lock
  Dockerfile
  compose.yaml
  .env.example
  README.md
  LICENSE
  SECURITY.md
  CONTRIBUTING.md
  CODE_OF_CONDUCT.md
  CHANGELOG.md
  .github/workflows/
```

### Configuration contract

| Environment variable | Purpose |
|---|---|
| `EASYSHARE_APP_URL` | Canonical trusted HTTPS origin |
| `EASYSHARE_CONTENT_URL` | Separate HTTPS content origin |
| `EASYSHARE_DATA_DIR` | Persistent private data root |
| `EASYSHARE_SECRET_KEY` | Session/CSRF signing key |
| `EASYSHARE_ENCRYPTION_KEY` | Authenticated encryption key for stored secrets |
| `EASYSHARE_CREDENTIAL_PEPPER` | HMAC key for low-entropy challenge/lookup protection |
| `EASYSHARE_TRUSTED_PROXIES` | Explicit proxy trust configuration |
| `EASYSHARE_ALLOW_PUBLIC` | Operator-level public policy override |
| `EASYSHARE_MAX_UPLOAD_MB` | Operator upload ceiling |
| `MAIL_ENABLED` | Optional SMTP delivery |
| `MAIL_HOST`, `MAIL_PORT` | SMTP endpoint |
| `MAIL_USERNAME`, `MAIL_PASSWORD` | SMTP credentials (secret injection preferred) |
| `MAIL_ENCRYPTION` | `ssl` or `starttls`; accept `tls` alias for STARTTLS |
| `MAIL_FROM_ADDRESS`, `MAIL_FROM_NAME` | Sender identity |

Support the existing Gmail-style configuration (`MAIL_MAILER=smtp`, `MAIL_HOST=smtp.gmail.com`, `MAIL_PORT=465`, `MAIL_ENCRYPTION=ssl`) as documented aliases; trim accidental whitespace in host configuration, not secrets. Use an app password if the account permits it, not normal Gmail password. Never commit actual credentials. Environment-provided secrets override dashboard values and cannot be viewed/modified via web. Validate required secrets and origin configuration at startup; never generate a new secret on each restart. CLI generates distinct keys with cryptographic randomness. Document secret rotation and backup recovery. Configuration examples use dummy domains and values only.

### Docker Compose

Provide web/API, content gateway, worker, isolated document converter and Caddy services (MCP stdio client optional); same immutable versioned app image where sensible. Bind externally only reverse proxy ports; internal services private. Persist SQLite, files, previews, locale overrides and settings. Converter receives bounded job input/output only, no database, secrets or network. Health checks, graceful shutdown, nonroot containers, read-only root filesystem where practical, restricted capabilities, memory/CPU limits and startup migration coordination. Separate content origin is mandatory for active HTML; do not make a single-origin fallback in production. Document local demo using synthetic data, and production DNS, TLS and two-site setup. Upgrade procedure: backup, stop conflicting workers, migrate once, start new version, health/rollback validation. No `latest` tag dependency for reproducible production install.

### Manual installation

Document supported Python/OS versions and pinned dependencies in the repository after implementation verification. Create virtual environment; install lockfile dependencies; install supported LibreOffice/PDF tooling; create dedicated nonroot user and private data paths; generate secrets; configure two origins; run migrations and bootstrap owner; configure Gunicorn, content service, worker and TLS proxy via service units; verify isolation and storage checks. Manual converter must have OS/container sandbox equivalent; if isolation unavailable disable DOCX previews, never run conversion unsandboxed. Provide commands with examples and clear prerequisites. CLI design: `easyshare init`, `easyshare migrate`, `easyshare user create-owner`, `easyshare user recover`, `easyshare doctor`, `easyshare backup`, `easyshare restore`, `easyshare worker`, `easyshare cleanup`. CLI recovery requires host filesystem privileges; never expose through recipient routes.

### Operational requirements

Health endpoints expose minimal status only; detailed diagnostics require admin. Structured redacted logs; configurable log rotation. Use local durable worker claims with atomic lease acquisition, bounded retries/backoff and cleanup; one conversion job at a time by default. Scheduled share checks are evaluated on every request, not dependent on worker punctuality. Fail closed if database/storage/policy unavailable. Use SQLite online backup and tested restore; document single-server limits and no HA claims. Target modest deployments (e.g. tens of concurrent viewers and thousands of artifacts); benchmark with representative files before claiming throughput. Storage capacity planning includes originals, versions, previews, trash and backups. No mandatory external dependency beyond optional SMTP and operator DNS/TLS infrastructure.

## 13. Development milestones and gates

Implement sequentially. Every milestone includes migrations, tests, documentation updates and a review. Do not mark complete based on UI screenshots alone. Use synthetic fixtures; no real confidential data during development. A milestone can be internally split into smaller PRs. Security requirements apply from the first route, not only the final milestone.

| Gate | Implementation | Exit criteria |
|---|---|---|
| G0 Foundation | Repo, MIT license, app factory, config, SQLite migrations, test fixtures, CI, professional neutral shell | Fresh install and migration test pass; no default credentials or external CDN dependency; secret checks fail closed |
| G1 Identity and localization | Owner bootstrap, login, roles, user CRUD, sessions, TOTP/recovery, en/fi and locale editor, branding | Role matrix and CSRF tests pass; last owner invariant; session revocation; localization fallback and injection tests |
| G2 Artifacts and isolation | Private uploads, HTML/ZIP, safe path handling, isolated viewer, PDF/images/DOCX conversion, worker | Direct URL and sandbox tests pass in real browsers; ZIP and converter adversarial fixtures pass; unsafe config disables preview |
| G3 Sharing | Multiple links, public/PIN/OTP/combined, recipients, sessions, schedules, expiry, revocation, invitations groundwork, folder links (FR-09) | Every auth mode and denial matrix passes; OTP abuse/replay tests; public policy race tests; no protected metadata leak |
| G4 Management | Files page filters, list/grid, folders/tags/favorites, bulk actions, trash, immutable versions, draft/publish | UI flows tested; fixed/latest behavior and public replacement warning verified; trash restore stays private; ownership checks |
| G5 Viewer and audit | Three viewing modes, focus/fullscreen/direct, watermark, recipient preview, file/share/global logs, CSV | No original download endpoint when denied; overlay persists in fullscreen; correct auth attribution; CSV safety and accessibility |
| G6 Communication | SMTP UI/test, templates and localization, QR, invites, notifications, presets, duplication | Fake SMTP integration tests; no secrets sent in invitations; template safety; notification dedupe; no SMTP install works |
| G7 Integrations | REST OpenAPI, scoped keys, idempotency, API page with Swagger UI and download (FR-10), MCP stdio tools, docs | UI/API/MCP authorization parity; public explicit scope/confirmation; token revocation; contract and MCP end-to-end tests |
| G8 Release | Diagnostics, backups, restore, Docker/manual guides, mobile/accessibility, hardening, license review, public demo | Fresh Docker and manual install checks, restore drill, security regression suite, dependency review, independent review and release checklist |

### Coding agent instructions

Before implementation, turn this PRD into a traceable task list keyed by FR, gate and test IDs. Propose architecture decision records for content isolation, session model, backup consistency and role boundaries. Resolve ambiguities with documented conservative defaults; do not invent additional public access routes or weaken security to make a demo work. Implement one gate at a time; run unit/integration/browser tests and report actual commands/results, failures and limitations. Keep migrations forward-compatible where possible. Update README and `.env.example` whenever configuration changes. Do not claim tests passed without running them. Never use real SMTP secrets in fixtures. Do not ship TODO placeholders for authorization, rate limiting, backup or HTML isolation. Any change to scope or security assumptions requires explicit review.

## 14. Acceptance test specification

Use pytest for policy/services/API, real temporary SQLite and filesystem for integration, Playwright for Chromium/Firefox/WebKit where supported, fake SMTP server for delivery, synthetic archive and HTML attack fixtures. Inject clock to test expiry deterministically; use parallel requests for race tests. Run tests against production-like separate HTTPS origins as well as local development. Each case must assert HTTP status, returned bytes/metadata and relevant audit/state where applicable.

| ID | Scenario | Expected result |
|---|---|---|
| AUTH-01 | First install; no users | No default login; only protected CLI creates owner |
| AUTH-02 | Publisher attempts other publisher's artifact, version, thumbnail, folder, export, share | Denied consistently, including guessed IDs and API |
| AUTH-03 | Admin tries create/modify owner or change SMTP | Denied; audit sensitive attempt |
| AUTH-04 | Suspend user with active session and API token | Subsequent requests denied; explicit choice for existing shares |
| AUTH-05 | CSRF missing/invalid on login, OTP request, mutation | Denied; no side effects |
| AUTH-06 | TOTP replay, recovery reuse, password reset replay | Denied; single-use semantics; prior sessions revoked |
| AUTH-07 | Last owner deletion or concurrent demotion | Prevented transactionally |
| AUTH-08 | Session fixation, expired or revoked session | Rotation on auth; old token rejected |
| UP-01 | Upload each supported format and paste HTML | Private draft, valid checksum and metadata |
| UP-02 | Oversized, disguised executable, invalid MIME, huge image | Reject or quarantine; no published bytes |
| UP-03 | ZIP traversal, absolute paths, symlink, case collision, duplicate, bomb | Reject safely; no write outside staging; cleanup |
| UP-04 | Valid ZIP with nested assets and relative page navigation | Supported assets render within policy; unauthorized assets denied |
| UP-05 | DOCX with external references/macros or converter timeout | No network or execution; bounded failure; no original exposed |
| UP-06 | Disk full or crash during upload | No partially published artifact; cleanup/recovery documented |
| SHARE-01 | Upload then guess original/static path | No unauthorized bytes |
| SHARE-02 | Public create without confirmation or policy permission | Denied; no link created |
| SHARE-03 | Public link with no registration | Opens anonymously; accurate audit |
| SHARE-04 | Protected link forwarded to unauthorized person | Gate only; no filename/thumbnail or bytes |
| SHARE-05 | Common PIN correct/wrong | Correct grants scoped session; wrong denied; rate limited |
| SHARE-06 | Individual PIN used, then revoked | Assigned/unverified attribution; only that grant blocked |
| SHARE-07 | Listed email OTP success | Verified email session, no account created |
| SHARE-08 | Unlisted email entered | Generic response, no OTP delivery, no access |
| SHARE-09 | OTP expired, replayed, wrong share/session, resend old code | Denied; atomic consume; no bypass under concurrency |
| SHARE-10 | Combined mode only OTP or wrong recipient PIN | No access until both correct for same grant |
| SHARE-11 | No SMTP configured or delivery fails | Public/PIN work; OTP fails closed; no downgrade |
| SHARE-12 | Link starts in future, expires, recipient expires | Denied outside effective window; UTC boundary correct |
| SHARE-13 | Revoke share, rotate URL/PIN, suspend file | Subsequent viewer/asset/download requests denied |
| SHARE-14 | Multiple links to one artifact | Independent settings, credentials, logs and revocation |
| SHARE-15 | Protected and public link coexist | Effective public exposure shown; warning before creation |
| SHARE-16 | Global public disable or restricted file toggle | Public links blocked/revoked per policy; no auto reactivation |
| SHARE-17 | Concurrent public create and restrict action | No invariant violation |
| SHARE-18 | Duplicate link or apply preset | Fresh URL and PINs, no inherited active sessions |
| SHARE-19 | Custom slug collision or reserved/path-like slug | Validation failure; no overwrite |
| SHARE-20 | QR decoded | Exact share URL, no access credentials |
| FOLD-01 | Folder link opened before and after authorization | Gate shows no folder or file names; index lists only published, non-trashed, non-suspended direct children |
| FOLD-02 | File moved out, trashed, suspended or folder link revoked | File or whole index denied on next request, including assets and downloads |
| FOLD-03 | Move, upload or publish into a folder with active links | Warning names the links; public folder link requires explicit confirmation; restricted file never listed publicly |
| FOLD-04 | Recipient requests a file outside the folder through the folder link | Denied; no cross-folder or cross-owner access |
| FOLD-05 | Delete folder with active folder links | Blocked until links revoked |
| DOC-01 | API page and OpenAPI download signed out, and with each role | Signed out denied; signed in renders with no external requests; JSON and YAML download match the repository document |
| VER-01 | Upload replacement draft | Old live links unchanged until explicit publication |
| VER-02 | Publish version with fixed and latest links | Fixed unchanged; latest switches atomically |
| VER-03 | Publish replacement with public latest link | Confirmation required; no implicit exposure |
| VER-04 | Rollback or delete referenced version | Rollback audited; unsafe deletion blocked |
| FILE-01 | Search/filter/tag/sort/list/grid/favorites | Results scoped to authorized files, correct effective visibility |
| FILE-02 | Folder cycle, depth overflow, cross-owner move | Rejected; no implicit access grant |
| FILE-03 | Bulk action mixed allowed and denied | Per-item outcomes; unauthorized unchanged |
| FILE-04 | Trash then restore | All links denied immediately; restore leaves shares inactive |
| VIEW-01 | Preview-only link calls official original download URL | Denied; UI explains copy limitation |
| VIEW-02 | Download-only HTML link | Attachment response only; no active preview |
| VIEW-03 | HTML game/dashboard/presentation with embedded JS | Supported local interactivity works without admin origin access |
| VIEW-04 | Focus/fullscreen and escape | Wrapper controls correct, watermark stays present, unsupported browsers fallback |
| VIEW-05 | Watermark on verified, individual PIN, anonymous share | Correct verified/unverified/anonymous labels, no false identity claims |
| VIEW-06 | Preview as recipient | Dummy simulation, no real credential or recipient-view event |
| ISO-01 | Uploaded JS reads parent DOM/cookies/storage | Blocked by sandbox/origin boundary |
| ISO-02 | Uploaded JS reads other artifact or guesses content path | Denied by scope/path/auth checks |
| ISO-03 | Direct content URL without valid lease | Denied; valid lease still sandboxed and scoped |
| ISO-04 | Lease copied, expired or revoked | Document bearer limitation; expiry/revocation enforced |
| ISO-05 | External fetch/image/script/font, forms, popup, top navigation | Baseline CSP/sandbox blocks supported vectors; residual self-navigation limitation documented and tested |
| ISO-06 | User uploads HTML with template expressions | Stored/rendered as isolated client content, never server evaluated |
| ISO-07 | Unsafe same-origin production config | Startup or preview fails closed, diagnostic failure |
| ISO-08 | Range/HEAD/static asset requests after revoke | Authorization enforced on every request; no shared cache bypass |
| ISO-09 | CSP or filename/header injection | Safe validated headers and attachment naming |
| LOG-01 | Gate visit, failed auth, authorized view, asset request, download | Distinct events; assets not counted as primary opens |
| LOG-02 | Log contents inspected after OTP/PIN/token creation | No raw credentials or secret URL segments |
| LOG-03 | CSV cells begin with =, +, -, @ or controls | Spreadsheet formula injection neutralized |
| LOG-04 | Publisher attempts other file's logs or aggregates | Denied/filtered correctly |
| LOG-05 | Analytics disabled | Essential security audit still written |
| MAIL-01 | SMTP TLS test with fake server and invalid cert | Valid delivery works; invalid certificate fails |
| MAIL-02 | Invitation to recipient list | Correct localized generic message, no file bytes or PIN |
| MAIL-03 | Editable template contains Jinja, HTML or CR/LF header input | No execution or injection; invalid placeholders rejected |
| MAIL-04 | Concurrent first successful access | Exactly one notification job for dedupe key |
| MAIL-05 | No SMTP or failed delivery | UI status accurate; retry bounded; no implicit auth change |
| LOC-01 | English/Finnish complete, add third language with missing keys | Correct fallback, persistent overrides after restart |
| LOC-02 | Malicious locale code, nested/nonstring JSON, injected markup | Reject or safely escape; no path traversal |
| LOC-03 | Invalid placeholder or missing mandatory email action | Validation error; previous valid template retained |
| API-01 | Missing, expired, revoked or insufficient-scope token | Denied; no cookie fallback |
| API-02 | API/MCP tries another owner's object or public publish | Same policy as UI; explicit confirmation/scope required |
| API-03 | Repeated idempotency key and conflicting payload | No duplicate resources; conflict for changed input; no PIN replay |
| API-04 | Concurrent update with stale generation | Conflict; no silent lost update |
| MCP-01 | Upload HTML, publish, share, revoke via stdio | End-to-end works with scoped token and accurate audit |
| MCP-02 | Path outside approved local root or remote URL fetch | Rejected; no arbitrary filesystem/network read |
| OPS-01 | Fresh Docker deployment with SMTP disabled | Bootstrap, private upload, PIN/public share and health work |
| OPS-02 | Manual deployment per docs | Same security boundaries and workflows verified |
| OPS-03 | Backup and restore fresh instance | Integrity checks pass; files, versions, settings and policies preserved; session/token policy applied |
| OPS-04 | Restart/worker crash during job | Durable retry/cleanup, bounded retries, no duplicate notification |
| OPS-05 | Concurrent viewers and writer load | No corruption, bounded busy errors, documented observed performance |
| OPS-06 | Diagnostic probes with bad origin/storage config | Accurate fail/warn/unknown; not false green |
| UI-01 | Desktop/mobile keyboard and screen reader smoke | Accessible navigation, labels, focus, errors and readable contrast |
| UI-02 | Upload/share usability test | Core actions reachable without advanced settings; private/public state obvious |
| UI-03 | Protected gate before auth | Branding only; no confidential metadata in DOM, response or network |

### Release checklist

- All mandatory tests pass; document browser-specific limitations rather than silently relaxing isolation.
- Threat model and independent security review completed; unresolved high-risk findings block production release.
- Dependency versions locked; vulnerability and license review completed; MIT LICENSE includes actual copyright holder chosen by maintainer.
- README, screenshots, quickstart, Docker/manual guide, HTML compatibility, access model, API/MCP, backup/restore, localization and security documentation complete.
- Demo instance uses synthetic content, no default admin credentials or telemetry.
- Institutional hosting/mail/privacy approval obtained before using confidential organizational data; incident response and data retention procedure documented.
- Name, domain and trademark availability checked separately before public branding.

## 15. Open source release and maintenance

MIT license for project code; third-party assets and dependencies retain their own licenses and notices. Maintain SECURITY.md with private vulnerability reporting channel and supported versions. CONTRIBUTING.md explains test commands, coding conventions, localization contributions and review requirements. Use semantic versioning, changelog, versioned container images, automated CI with unit/integration/browser tests, dependency scans and release artifacts. Provide an OpenAPI document and MCP configuration examples. Document no telemetry by default and optional outbound SMTP. No unsupported promises about security or browser compatibility. Avoid publishing organization-specific logos, credentials or sample confidential documents in the repository.

## 16. Explicit assumptions and unresolved implementation risks

- Easy Share is the requested working name, not a verified trademark or repository availability result.
- The UI direction is professional neutral; exact visual details may be iterated without weakening functional contracts.
- Round-two defaults carried forward: bulk operations, trash, custom slugs, direct viewing, presets, drafts, CSV and TOTP. Custom user passwords/PINs and global command palette were not selected; generated PINs only. API and MCP are included in initial scope as requested, with local stdio MCP transport as the conservative implementation decision.
- Separate content site, opaque sandbox and short-lived leases make static hosting less permissive than GitHub Pages. A lease is a short-lived bearer credential, and active HTML may still navigate or leak data through browser behaviors. Strict compatibility and absolute exfiltration prevention cannot both be promised. A security review must validate the chosen isolation and policy before confidential use. Inert previews are safer for highly sensitive content.
- Email verification establishes mailbox control, not a person's legal identity. Gmail SMTP is optional and its organizational suitability is unverified. Shared and individual PINs do not establish identity. Screenshot/recording and source extraction cannot be prevented reliably.
- SQLite is appropriate for single-server modest workloads; real capacity requires benchmark results. No production performance/security audit has been performed for this specification.
- Manual installation requires safe converter isolation and separate content domain/TLS. If these prerequisites cannot be met, disable active HTML or DOCX previews as applicable rather than weaken controls.
- The PRD specifies implementation requirements; no application, infrastructure, tests or external integrations have been built or verified yet.

**End of specification.**
