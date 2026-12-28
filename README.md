# Wedding Memories

A single-event wedding album with a French interface. A guest scans the invitation, chooses a nickname and selects photos from a phone. Open galleries check for updates every five seconds while visible. An unchanged album returns an empty response to avoid repeatedly transferring the entire checklist. Tap a photo to enlarge it, swipe or use the arrow keys to navigate, and use the download button to save a copy.

## Docker Compose

Copy `.env.example` to `.env` and customize `FIRST_NAME`, `SECOND_NAME` and `WEDDING_DATE`. Set `ALBUM_URL` to the exact origin guests will open, without a path. Set `BIND_ADDRESS` to the host interface that should accept connections. The default 127.0.0.1 is for local testing only.

- For trusted Wi-Fi, use the same private address in both settings, for example `BIND_ADDRESS=192.168.1.25` and `ALBUM_URL=http://192.168.1.25:8766`. Reserve the address before printing invitations.
- For HTTPS, set `ALBUM_URL=https://album.example.org` with your own host, keep the loopback binding and proxy the root to `127.0.0.1:8766` on the same host. Preserve the Host header, allow 20 MiB request bodies and disable caching of private responses.

```sh
docker compose pull
docker compose up -d --wait
docker compose cp wedding:/app/instance/invitation.png ./invitation.png
```

Scan the copied image to join. The album requires a valid invitation even on loopback. Keep the PNG private. Recopy it after changing the origin. Test the QR from a guest device before printing. The public GitHub repository contains only sample settings. Keep actual event settings and the invitation out of Git.

The named volume `album` persists uploads, session keys and the QR code. Back it up with the container stopped. Removing this volume deletes the event.

GitHub Actions tests pull requests and pushes to `master`. After successful verification on `master`, it publishes `ghcr.io/kinouzero/wedding-memories:latest` and `sha-<full-commit-id>` for Linux AMD64 and ARM64. To pin this release, set `WEDDING_IMAGE=ghcr.io/kinouzero/wedding-memories:0.1.0` in `.env`. To build locally, use `docker build -t wedding:local .` and set `WEDDING_IMAGE=wedding:local` in `.env`, skipping the pull step.

## Admin dashboard

Set `ADMIN_PASSWORD` in the private Compose `.env` file or inject it through the deployment environment. Leave it empty to disable admin sign-in. There is no default password. Keep the password out of Git and use HTTPS outside loopback. Restart or recreate the app after changing the value.

Follow **Administration** on the home page or visit `/admin` to open the dashboard after sign-in. Select **Photos** at `/admin/gallery` to download or manage photos. Access requires the admin password even for invited guests. Admin sessions expire after one hour, sign-out or a server restart. The server allows ten login attempts per minute per connecting address. A reverse proxy can share this limit across clients. Run one application process per album.

- Open **QR code** at `/admin/qr` to print the invitation with the couple’s names and date or download the PNG. The preview, printout, download and local PNG all use the same heart-shaped QR code. Print at the suggested width of 100 mm and test a paper proof with a phone. The QR image endpoint requires an active admin session. Previously distributed invitations still work.
- **Tableau de bord** at `/admin/dashboard` shows registrations, stored photos, untagged photos and completed challenges. Select **Actualiser** for a fresh snapshot. The table shows 25 guest sessions per page, including guests without photos. A nickname change updates that session. Separate browsers or expired sessions can register the same person twice. The challenge count per guest uses distinct active challenge IDs, so several photos for one challenge count once. Deleted photos no longer count.
- **Tout télécharger (.zip)** prepares a consistent snapshot in the background. The browser shows preparation progress, then downloads full-resolution JPEGs named `photo-000001.jpg`, etc. No thumbnails, credentials or database files are included. One download can run at a time. ZIP64 permits archives larger than 4 GiB. Already compressed JPEGs are stored without recompression.
- The server keeps one private, temporary ZIP for up to 15 minutes on the album volume. It can reuse this snapshot for repeated downloads and HTTP range requests. Deletions invalidate it. If the volume lacks space for another copy plus a 256 MiB reserve, the server streams directly without range support. Allow long downloads and preserve Range, If-Range, ETag and Content-Range headers at the proxy.
- Use the trash icon to remove one photo. Check multiple photos or select displayed photos to remove up to 200 at once. Review the thumbnails before confirming. Deletion is permanent in the live album. Existing downloads and backups are unaffected. If a selected photo has already been removed, the server rejects the entire selection.
- Open guest galleries refresh after deletions. A challenge becomes incomplete when its last photo is removed.

SQLite uses WAL mode. Keep the volume on local storage. Before upgrading, back up the volume with the service stopped or use a consistent SQLite online backup and copy the invitation and session files. Downgrading to a previous release requires restoring its matching backup.

- Schema version 4 recovers contributing sessions from existing upload IDs and uses the latest photo nickname for each. Earlier sign-ins without a retained photo cannot be reconstructed.
- Schema version 5 indexes gallery metadata so pagination does not read full-resolution images. The first startup may take longer while SQLite builds the index. It also stores a fingerprint of each subsequently deleted upload ID for the lifetime of the album. Retrying that same request returns HTTP 410 and cannot restore a moderated photo. A new upload with a new ID is still allowed.

## Photo challenges

The default list follows the ten numbered challenges on the wedding stationery. Edit [challenges.json](challenges.json). This UTF-8 JSON object maps stable IDs to guest-facing labels. The file order determines checklist order. Example:

```json
{
  "table-group": "Une photo de groupe de votre table",
  "crowd": "Le plus de monde dans une seule photo"
}
```

Use unique IDs of 1–48 lowercase ASCII letters, digits, underscores or hyphens, starting with a letter or digit. Labels must be 1–100 characters. Use `{}` to disable challenges. Compose mounts the file read-only. Run `docker compose up -d --force-recreate --wait` after edits to the file or environment.

A challenge is checked for everyone once any guest shares a matching photo. Tap a challenge to preselect it or upload directly. Each photo has its own selector that defaults to **Sans défi** for direct uploads. Multiple photos may use the same challenge. Keep the ID when renaming a challenge. If an ID is removed, existing photos retain the label recorded at upload. Never repurpose an existing ID. The database migration keeps earlier photos untagged.

## Privacy and storage

- Anyone with the QR code can join, view and download all photos, and forward the invitation to others. A nickname is a display name, can be reused by others and is remembered for 48 hours in the same browser. Tap the nickname to change it for future uploads. The admin can see the nickname from registration onward. Registration records persist for the lifetime of the album, even after photo deletion. No email address or IP address is stored in this registry.
- Select up to 12 images per batch, each up to 20 MiB and 52 megapixels. The app accepts still JPEG, PNG, WebP, HEIC/HEIF and AVIF images. A browser without a HEIC decoder may show the filename until conversion. Each side must fit the JPEG limit of 65,500 pixels.
- New downloads and ZIP exports use the full-resolution JPEG. The gallery uses thumbnails up to 600 pixels. Full-size photos are read in bounded chunks. A download already in progress may finish after a photo is removed. Existing photos are unchanged. The server applies orientation, removes private metadata, converts supported color profiles to sRGB and places transparent pixels on white.
- For grayscale and RGB JPEGs without an embedded color profile, `jpegtran` preserves the compressed coefficients when the orientation can be applied without cropping. Other images use JPEG quality 95 with 4:4:4 color sampling. This conversion is lossy. Keep originals separately and allow extra disk space for full-resolution files.
- Leave the page open during upload. Retry failed items in the same dialog to reuse upload IDs. The server allows 60 uploads per guest per minute. A 10 GiB database size check limits uploads. Check available disk space before the event.
- Back up the Compose volume privately with the service stopped. It contains `album.sqlite`, the invitation secret, session key and QR code. Preserve these across restarts. Data remains on disk without automatic expiration. Backups are manual.

## Checks

Use Python 3.14 with libjpeg-turbo's `jpegtran` on PATH for development. Run the application with Docker Compose. The image reads `ALBUM_URL` from the environment, listens on port 8766 and requires an invitation even for local requests.

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m playwright install chromium webkit
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m tests.browser
node --check static/app.js
node --check static/admin.js
actionlint
docker compose config --quiet
docker build -t wedding:check .
WEDDING_IMAGE=wedding:check .venv/bin/python -m tests.compose
```

The Compose test requires port 8766 on loopback, uses an isolated project and removes its temporary volume. The tests use temporary databases. The browser test simulates two remote guests over loopback and checks the invitation, nickname persistence, batch uploads, live updates, invalid media, photo navigation, admin-only QR printing, exports and moderation.

## Assets

DM Sans, Cormorant Garamond and Great Vibes are served locally. License files are under `static/fonts/`.
