# LabelMe on Modal

Run the [LabelMe](https://github.com/wkentaro/labelme) image annotation tool on [Modal](https://modal.com) with one command. No VM, no Docker Compose, no infra setup — a single Python file boots the entire stack inside one Modal container and gives you a public URL.

> Demo / tutorial project. Modelled on the same pattern as [CVAT on Modal](https://github.com/cvat-ai/cvat). See [Known limitations](#known-limitations) before using in production.

---

## What's inside

All services run inside one Modal container, managed by `supervisord`:

| Service | Role | Internal port |
|---------|------|---------------|
| Xvfb | Virtual framebuffer (headless X11 display) | — (display :99) |
| LabelMe | Qt5 image annotation GUI on virtual display | — (GUI process) |
| x11vnc | VNC server exposing the virtual display | 5900 |
| websockify | WebSocket-to-VNC bridge + noVNC static file server | 6080 |
| noVNC | Browser-based VNC client (HTML5/JS) | served by websockify |
| FastAPI | REST API — image upload, annotation CRUD, COCO export | 8000 |
| Nginx | Reverse proxy (single entry point) | **8080** (exposed by Modal) |

---

## Why noVNC?

LabelMe is a Qt5 desktop application — it has no built-in web server mode. The cleanest way to expose it over HTTP is:

```
Browser ← HTTPS → Modal proxy → nginx:8080 → websockify:6080 → x11vnc:5900 → Xvfb display :99 → LabelMe GUI
```

The `noVNC` JavaScript client renders the VNC stream in a `<canvas>` element, giving you the full LabelMe GUI in any modern browser with no plugins required.

The FastAPI REST API runs in parallel, giving programmatic access to the same `/data/images/` directory that LabelMe reads from.

---

## URL routes

| Path | What you get |
|------|-------------|
| `/` | Redirects to `/vnc/` |
| `/vnc/` | LabelMe GUI via noVNC (full annotation interface) |
| `/api/docs` | REST API — Swagger interactive docs |
| `/api/health` | Health check JSON |
| `/api/images` | List uploaded images |
| `/api/annotations` | List annotation files |
| `/api/stats` | Annotation statistics |

---

## Prerequisites

- A free [Modal account](https://modal.com)
- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/) (or any tool that can install `modal`)

---

## Setup

```bash
# Install the Modal CLI
uv pip install modal

# One-time auth — opens a browser
uv run modal setup
```

---

## Run it

**Ephemeral (hot-reload on save — best for development):**
```bash
uv run modal serve modal_labelme_app.py
```

**Persistent deployment:**
```bash
uv run modal deploy modal_labelme_app.py
```

Modal prints a public `https://…modal.run` URL. Open it — you'll be redirected to the LabelMe GUI running in your browser via noVNC.

---

## What to expect on first run

1. **Image build (~5–10 min, runs once).** Modal builds and caches the image. Steps: system packages (Xvfb, x11vnc, Qt libs, nginx, supervisor), noVNC download, pip install (labelme, PyQt5, fastapi, websockify). Subsequent `modal serve` / `modal deploy` calls skip this entirely.

2. **Cold start (~30–60 s).** On every new container, the boot script:
   - Creates `/data/images/` directory
   - Starts Xvfb on display `:99` (1280×900×24)
   - Writes the noVNC `index.html` redirect
   - Execs `supervisord` which starts: LabelMe → x11vnc → websockify → FastAPI → nginx

3. **Port 8080 reachable.** `modal serve` logs print `✓ Port 8080 reachable after Xs` once nginx is listening. The GUI should be fully interactive by then.

---

## Annotating images

### Via the GUI (recommended)

1. Open `/vnc/` — the LabelMe interface appears in your browser
2. LabelMe opens the `/data/images/` directory automatically
3. Use **Open Dir** or **Next Image** to browse images
4. Annotate with polygons, rectangles, circles, or points
5. Save — annotation is written as `<imagename>.json` next to the image

### Via the REST API

```bash
# Upload an image
curl -X POST https://your-deployment.modal.run/api/images/upload \
  -F "file=@/path/to/image.jpg"

# → returns: { "id": "uuid-here", ... }

# List images
curl https://your-deployment.modal.run/api/images

# Get annotation JSON (after annotating in the GUI)
curl https://your-deployment.modal.run/api/annotations/uuid-here

# Export all annotations to COCO format
curl -X POST https://your-deployment.modal.run/api/convert/coco

# View statistics
curl https://your-deployment.modal.run/api/stats
```

---

## Log signals

| Log line | Meaning |
|----------|---------|
| `[boot] Xvfb ready after …` | Virtual display is initialized |
| `[boot] noVNC index.html written.` | Browser redirect page is ready |
| `[boot] Boot complete. Launching supervisord...` | All pre-flight done |
| `✓ Port 8080 reachable after Xs` | Nginx is up; GUI is accessible |
| `[curl-diag] stderr: … HTTP/1.1 302` | Nginx returning redirect — you're good |

---

## Persistent storage

By default, all data (uploaded images, annotation JSON files) is ephemeral — it lives only for the life of the container.

To persist across cold starts, uncomment the `modal.Volume` lines in `modal_labelme_app.py`:

```python
# In modal_labelme_app.py, uncomment:
data_volume = modal.Volume.from_name("labelme-data", create_if_missing=True)

# And in @app.function():
# volumes={"/data": data_volume},
```

---

## Troubleshooting

**LabelMe GUI shows a black screen or doesn't connect.**  
Xvfb may still be starting. Wait 10–20 s and reload. The noVNC client has auto-reconnect enabled (`reconnect_delay=3000`).

**noVNC shows "Disconnected" immediately.**  
Check `modal serve` logs for x11vnc or websockify errors. Usually Xvfb didn't start cleanly — the lock file check in the boot script should catch this, but cold-start timing can vary.

**LabelMe crashes on startup (Qt platform error).**  
A required `libxcb-*` library may be missing. The `apt_install` list in `modal_labelme_app.py` covers the standard set for PyQt5 on Debian — if you hit a new error, add the missing library there and redeploy.

**API 404 on `/api/annotations/{id}`.**  
The annotation JSON doesn't exist yet. Annotate the image in the GUI at `/vnc/` first, then save. LabelMe writes `<uuid>.json` to `/data/images/`.

**Port 8080 timeout (180 s).**  
Scroll up in `modal serve` logs for the first error after `[boot]`. Common causes:
- LabelMe Qt crash (missing xcb library — check stderr)
- x11vnc failed to connect to display (Xvfb not ready — increase sleep in boot script)
- websockify port conflict

---

## Known limitations

| Limitation | Notes |
|------------|-------|
| **Ephemeral data** | Every cold start = fresh workspace. Mount a `modal.Volume` at `/data` to persist images and annotations. |
| **~30–60 s cold start** | Xvfb + Qt GUI startup on every new container. |
| **Single user** | One VNC session shared across all browser tabs. Multiple simultaneous annotators would see the same screen. |
| **Single container** | `max_containers=1`. Scaling requires decoupling the GUI (VNC) from the API. |
| **No authentication** | The noVNC session and REST API are open. Add Modal Secrets + a reverse-proxy auth layer for multi-user deployments. |
| **No auto-annotation** | No ML model integration. Possible v2 addition: a Modal serverless function running a segmentation model. |

---

## Architecture

```
Browser
  │
  ▼ HTTPS
Modal proxy
  │
  ▼ HTTP/WS port 8080
Nginx (reverse proxy)
  ├── /vnc/   → websockify:6080 (noVNC web client + WS→TCP bridge)
  │               │
  │               ▼ TCP VNC port 5900
  │           x11vnc (VNC server)
  │               │
  │               ▼ X11 display :99
  │           Xvfb (virtual framebuffer)
  │               │
  │               ▼ renders to display :99
  │           LabelMe (Qt5 annotation GUI)
  │
  └── /api/   → FastAPI:8000 (REST API)
                  │
                  ▼ reads/writes
              /data/images/ (images + annotation JSON files)
```

---

## v2 roadmap

- [ ] Modal Volume for persistent data (survives cold starts)
- [ ] Modal Secrets for API authentication
- [ ] Separate Modal function for ML auto-annotation (SAM / YOLO)
- [ ] Multi-user support (separate VNC sessions per user)
- [ ] Label configuration file via Modal Volume
- [ ] Webhook on annotation save (notify external systems)

---

## License

MIT. LabelMe is MIT-licensed; see [wkentaro/labelme](https://github.com/wkentaro/labelme).
