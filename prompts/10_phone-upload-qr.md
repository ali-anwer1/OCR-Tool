# 10: Phone upload via QR code (LAN, opt-in)

**Order:** after 09 is committed. **The normal desktop upload stays exactly as it is.** This only adds a second way in.

## Goal
On the desktop the user clicks **Phone upload** and a QR code appears. They scan it with their phone, take a photo, and the photo
appears in the desktop run list moments later, processed like any other upload.

## Security model (non-negotiable)
The main app has no login and holds client documents, so it **stays bound to `127.0.0.1`**. Phone access goes through a separate, minimal server:
- **A second FastAPI app** (`src/ocrtool/phone.py`, e.g. `create_phone_app(...)`) served by its own uvicorn `Server` on `0.0.0.0:<phone_port>`.
  The default port is 8766, configurable via the `ui --phone-port` option.
  It runs **only while a phone session is active**, started and stopped from the main app.
- **It exposes only:**
  - `GET /m/{token}`: the mobile page
  - `POST /m/{token}/upload`
  - `GET /m/{token}/status`: this session's uploads and their job status
- **Everything else returns 404:** no runs list, no files, no other API routes, no static directory listing.
- **Session tokens:**
  - The token is `secrets.token_urlsafe(24)`, compared with `secrets.compare_digest`.
  - Sessions expire after 15 minutes by default (options 5/15/30/60) and allow at most 20 uploads.
  - Only one session exists at a time; starting a new one invalidates the old token.
  - When the session expires or is stopped, the phone server shuts down.
- **Upload limits:**
  - Only one upload at a time per session; a second simultaneous upload gets 429.
  - The upload size cap and allowed file types are the same as the main upload.
  - **Reuse the existing `JobManager` submit/validation path; don't duplicate the validation.**
- **Response headers:** `Cache-Control: no-store`, `Referrer-Policy: no-referrer` (the token is in the URL), `X-Content-Type-Options: nosniff`,
  and a strict `Content-Security-Policy` (self only; inline scripts allowed only via a nonce or by moving them to a file served by the phone app).
- **Logging:** never log the full token. Log only its first 4 characters.
- **No HTTPS:** a self-signed certificate triggers scary phone warnings. Document that this feature is plain HTTP and only for a trusted office or home Wi-Fi.

## Main app (localhost only) endpoints
- **`POST /api/phone/session`** `{minutes?: int, mode?: "document"|"photo"|"handwriting"}` returns:
  - `url`: `http://<lan-ip>:<port>/m/<token>`
  - `qr_svg`
  - `expires_at`
  - `lan_ips`: all candidate LAN IPv4 addresses, so the user can switch if the first one is wrong

  It starts the phone server if it isn't running.
  - **Choosing the LAN IP:** enumerate the non-loopback IPv4 addresses and prefer private ranges (`192.168/16`, `10/8`, `172.16/12`).
    Avoid virtual adapter ranges where possible (e.g. WSL/Hyper-V `172.x` addresses whose interface name contains vEthernet/WSL, if detectable).
- **`GET /api/phone/session`:** status (active, expiry, uploads received: run_id, filename, status).
- **`DELETE /api/phone/session`:** stops the session and the phone server.
- **Stop on exit:** when the main app shuts down, the phone server must stop too, inside the lifespan.
- **QR code:** add the dependency `segno` to `pyproject.toml`. It's pure Python with no network use at runtime. Render an SVG.
  - Update `docs/getting-started.md`: after pulling this change, re-run `pip install -e ".[dev]"` once while online.

## Mobile page (served by the phone app)
- **No CDNs:** plain HTML, CSS and JS, sized for phones, with large touch targets (at least 48 px).
- **Content, top to bottom:**
  1. Title "Send to OCR Plus" and the computer name, so the user knows where the photo is going.
  2. A mode selector with three big buttons, **Document / Photo / Handwriting**, pre-selected from the session's mode (default **Photo**).
  3. **Take photo**: `<input type="file" accept="image/*" capture="environment">`.
  4. **Choose from gallery / files**: `<input type="file" accept="image/jpeg,image/png,application/pdf">`.
  5. An upload progress bar (XHR progress events). On success: "Sent ✓ — it's on your computer now", plus a **Take another** button.
  6. A list of this session's uploads with their status, polling `/status` every 3 s.
  7. The session countdown. When the session expires: "This link has expired — scan a new QR code on the computer."
- **HEIC:** if an iPhone sends HEIC, reject it with a clear message: "This photo is in HEIC format. On iPhone: Settings → Camera → Formats → Most Compatible, then try again."
  (Do not add HEIC decoding in this prompt.)
- The phone uses the normal file-input camera capture, which works over plain HTTP. **Don't use `getUserMedia`**; it requires HTTPS.

## Desktop UI
- Add a **Phone upload** button next to **+ Upload Document**. It opens a dialog with:
  - The QR code, the URL as selectable text, and a **Network** dropdown when there are several LAN IPs (changing it regenerates the QR).
  - A mode selector, the session length, and the countdown.
  - A live list of received uploads, each with an **Open** button.
  - **Stop** and **New code** buttons.
- **When a phone upload arrives:** show a toast ("New photo from phone — Open") and refresh the runs list, even with the dialog closed.
- **First-time firewall hint**, shown in the dialog: "The first time, Windows may ask whether to allow Python on the network. Choose **Private networks** only, then click Allow."
- **Settings:** add the phone port and the default session length.

## Tests
Never bind real ports in tests: make the server runner injectable or mocked.
- **Phone app via TestClient:**
  - A valid token upload creates a job through `JobManager`.
  - Invalid or expired tokens get 404; the 21st upload gets 429 or 403.
  - A concurrent upload gets 429.
  - HEIC gets 415 with the friendly message.
  - Unknown routes get 404, and `/api/runs` and `/api/runs/{id}/files/...` are **not** reachable on the phone app.
  - The security headers are present.
- **Main app:**
  - Session create, get and delete.
  - A new session invalidates the old token.
  - Expiry stops the server (with a mocked clock).
  - `lan_ips` selection logic, with mocked interfaces.
- The QR SVG decodes to the session URL, or at minimum contains it, if decoding needs another library.

## Docs
- **New `docs/phone-upload.md`** (non-technical):
  - steps with screenshot placeholders
  - "same Wi-Fi as the computer"
  - the firewall prompt
  - why codes expire
  - "don't use on public Wi-Fi"
- Add `phone-upload` to the help-drawer whitelist from prompt 09.
- **`docs/troubleshooting.md`:** add entries for "phone can't open the link":
  - different network or guest Wi-Fi blocks devices from seeing each other
  - firewall blocked → how to allow it on Private networks
  - wrong network adapter → pick another in the **Network** dropdown
  - code expired
- Add one line to `README.md`.

Commit: `feat(phone): QR-code phone upload over LAN with expiring single-session token`
