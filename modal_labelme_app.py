"""Serve LabelMe on Modal — all-in-one container.

Services running inside one Modal container via supervisord:
  LabelMe    — Qt5 image annotation GUI on virtual display :{DISPLAY_NUM}
  x11vnc     — VNC server exposing the virtual display over TCP port 5900
  websockify — WebSocket-to-TCP bridge + noVNC static file server (port 6080)
  noVNC      — browser-based VNC client (HTML5/JS; served by websockify)
  FastAPI    — REST API for annotation management + format conversion (port 8000)
  Nginx      — reverse proxy; single public entry point (port 8080)

Xvfb (virtual framebuffer) is launched by the boot script BEFORE supervisord starts,
so the display :99 is available when supervised services begin.

Image build time: ~5–10 min (Python deps + Qt libs; cached after first deploy).
Cold-start time: ~30–60 s (Xvfb init + LabelMe Qt startup + supervisord).

Run:
    modal serve modal_labelme_app.py   # ephemeral, hot-reload on save
    modal deploy modal_labelme_app.py  # persistent deployment

Open the printed https://…modal.run URL:
  /         → redirects to LabelMe GUI (noVNC browser client)
  /vnc/     → LabelMe GUI in your browser via noVNC
  /api/docs → REST API — Swagger interactive docs

Data persists at /data/images (images + annotation JSON files) inside the container.
To survive cold starts, uncomment the modal.Volume lines near the bottom of this file.
"""

import modal

# ── Version pins ──────────────────────────────────────────────────────────────
LABELME_VERSION = "5.5.0"   # https://github.com/wkentaro/labelme/releases
NOVNC_VERSION = "1.5.0"     # https://github.com/novnc/noVNC/releases

# ── Virtual display settings ─────────────────────────────────────────────────
DISPLAY_NUM = 99       # Xvfb display number (:99)
DISPLAY_WIDTH = 1280   # px
DISPLAY_HEIGHT = 900   # px

# ─────────────────────────────────────────────────────────────────────────────
# Nginx config — single port facing Modal's web proxy.
#
# Nginx listens on 8080 (the @modal.web_server port).
# Routes:
#   /         → 302 redirect to /vnc/vnc.html (LabelMe GUI via noVNC)
#   /vnc/     → websockify on port 6080 (noVNC web client + WS-to-VNC bridge)
#   /api/     → FastAPI on port 8000 (annotation REST API)
#
# The trailing slash in each proxy_pass strips the location prefix before
# forwarding upstream — nginx strips /vnc/ before sending to websockify, and
# strips /api/ before sending to FastAPI.
# ─────────────────────────────────────────────────────────────────────────────
NGINX_CONF = r"""
worker_processes 1;
error_log stderr warn;
pid /tmp/nginx.pid;

events {
    worker_connections 256;
}

http {
    include /etc/nginx/mime.types;
    default_type application/octet-stream;
    sendfile on;
    client_max_body_size 256M;
    access_log /dev/stdout;

    upstream novnc_backend {
        server 127.0.0.1:6080;
    }

    upstream fastapi_backend {
        server 127.0.0.1:8000;
    }

    server {
        listen 8080;
        server_name _;

        # Root: auto-redirect into LabelMe GUI
        # path=vnc/websockify tells noVNC where to establish its WebSocket:
        #   browser → wss://<host>/vnc/websockify
        #   nginx strips /vnc/ → websockify sees /websockify ✓
        location = / {
            return 302 /vnc/vnc.html?autoconnect=true&reconnect=true&reconnect_delay=3000&resize=scale&path=vnc/websockify;
        }

        # noVNC web client + VNC WebSocket bridge
        # WebSocket upgrade headers are required for the VNC tunnel.
        location /vnc/ {
            proxy_pass http://novnc_backend/;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto https;
            proxy_http_version 1.1;
            proxy_set_header Upgrade $http_upgrade;
            proxy_set_header Connection "upgrade";
            proxy_read_timeout 3600;
            proxy_connect_timeout 60;
        }

        # FastAPI REST API + Swagger docs
        location /api/ {
            proxy_pass http://fastapi_backend/;
            proxy_set_header Host $http_host;
            proxy_set_header X-Real-IP $remote_addr;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_set_header X-Forwarded-Proto https;
            proxy_read_timeout 300;
            proxy_connect_timeout 60;
        }
    }
}
"""

# ─────────────────────────────────────────────────────────────────────────────
# Supervisord config — manages all long-running services.
#
# Xvfb is NOT here — it is started by the boot script before supervisord so
# the display is guaranteed ready when LabelMe (priority 10) starts.
#
# Priority order:
#   labelme(10) → x11vnc(20) → websockify(30) → fastapi(40) → nginx(50)
#
# Nginx starts last so "port 8080 reachable" means the full stack is ready.
# ─────────────────────────────────────────────────────────────────────────────
SUPERVISORD_CONF = f"""
[supervisord]
nodaemon=true
logfile=/dev/null
logfile_maxbytes=0
childlogdir=/tmp

[program:labelme]
priority=10
command=labelme /data/images
directory=/data
autostart=true
autorestart=true
startretries=5
environment=DISPLAY=":{DISPLAY_NUM}",QT_QPA_PLATFORM="xcb",HOME="/root",LABELME_DATA="/data"
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0

[program:x11vnc]
priority=20
command=x11vnc -display :{DISPLAY_NUM} -nopw -listen 127.0.0.1 -rfbport 5900 -shared -forever -noxdamage -quiet
autostart=true
autorestart=true
startretries=5
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0

[program:websockify]
priority=30
command=websockify --web /opt/novnc --heartbeat 30 --listen-host 127.0.0.1 6080 127.0.0.1:5900
autostart=true
autorestart=true
startretries=5
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0

[program:fastapi]
priority=40
command=uvicorn labelme_api:app --host 127.0.0.1 --port 8000 --root-path /api
directory=/opt/labelme-server
autostart=true
autorestart=true
startretries=5
environment=DATA_DIR="/data",PYTHONPATH="/opt/labelme-server"
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0

[program:nginx]
priority=50
command=nginx -c /tmp/nginx.conf -g "daemon off;"
autostart=true
autorestart=true
startretries=3
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
stderr_logfile=/dev/stderr
stderr_logfile_maxbytes=0
"""

# ─────────────────────────────────────────────────────────────────────────────
# FastAPI application source — embedded as a string constant and written to
# /opt/labelme-server/labelme_api.py at image build time via run_function().
#
# Provides REST endpoints for:
#   - Image upload / download / listing
#   - Annotation CRUD (LabelMe JSON format)
#   - COCO format export
#   - Statistics
# ─────────────────────────────────────────────────────────────────────────────
FASTAPI_APP = '''
"""LabelMe REST API — annotation file management and COCO format export.

This API complements the LabelMe GUI (accessible via /vnc/ in your browser).
LabelMe saves annotation JSON files alongside images in /data/images/.
This API lets you upload images programmatically, retrieve annotations,
and export to COCO format.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

# ── Config ────────────────────────────────────────────────────────────────────
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
# LabelMe saves annotation JSON files alongside images in the same directory.
IMAGES_DIR = DATA_DIR / "images"

SUPPORTED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp", ".gif"}

# Ensure directories exist on startup
IMAGES_DIR.mkdir(parents=True, exist_ok=True)

# ── FastAPI app ───────────────────────────────────────────────────────────────
app = FastAPI(
    title="LabelMe Modal Server API",
    description=(
        "REST API for LabelMe annotation management.\\n\\n"
        "**Workflow:**\\n"
        "1. Upload images via `POST /images/upload`\\n"
        "2. Open `/vnc/` to annotate them in the LabelMe GUI\\n"
        "3. Retrieve annotations via `GET /annotations/{image_id}`\\n"
        "4. Export to COCO format via `POST /convert/coco`"
    ),
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


_SAFE_ID_RE = re.compile(r'^[a-zA-Z0-9_.-]{1,200}$')
_IMAGES_DIR_RESOLVED: Optional[Path] = None


def _safe_images_dir() -> Path:
    """Return the resolved absolute path of IMAGES_DIR (cached)."""
    global _IMAGES_DIR_RESOLVED
    if _IMAGES_DIR_RESOLVED is None:
        _IMAGES_DIR_RESOLVED = IMAGES_DIR.resolve()
    return _IMAGES_DIR_RESOLVED


def _validate_image_id(image_id: str) -> None:
    """Reject image IDs containing path traversal or unexpected characters."""
    if not _SAFE_ID_RE.match(image_id):
        raise HTTPException(400, detail="Invalid image ID format.")


def _find_image(image_id: str) -> Optional[Path]:
    """Return the resolved image Path for a given ID, or None if not found."""
    _validate_image_id(image_id)
    base = _safe_images_dir()
    for ext in SUPPORTED_IMAGE_EXTS:
        p = (IMAGES_DIR / f"{image_id}{ext}").resolve()
        if not str(p).startswith(str(base)):
            return None
        if p.exists():
            return p
    return None


def _annotation_path(image_id: str) -> Path:
    """Return the resolved annotation JSON path, confined to IMAGES_DIR."""
    _validate_image_id(image_id)
    p = (IMAGES_DIR / f"{image_id}.json").resolve()
    if not str(p).startswith(str(_safe_images_dir())):
        raise HTTPException(400, detail="Invalid image ID.")
    return p


# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/health", tags=["System"])
async def health():
    """Health check — returns OK when the API is running."""
    return {
        "status": "ok",
        "service": "labelme-modal-server",
        "data_dir": str(DATA_DIR),
    }


# ── Images ────────────────────────────────────────────────────────────────────

@app.get("/images", tags=["Images"])
async def list_images():
    """List all images available for annotation."""
    images = []
    for f in sorted(IMAGES_DIR.iterdir()):
        if f.suffix.lower() in SUPPORTED_IMAGE_EXTS:
            ann_file = _annotation_path(f.stem)
            images.append({
                "id": f.stem,
                "filename": f.name,
                "size_bytes": f.stat().st_size,
                "has_annotation": ann_file.exists(),
            })
    return {"images": images, "count": len(images)}


@app.post("/images/upload", tags=["Images"], status_code=201)
async def upload_image(file: UploadFile = File(...)):
    """Upload an image for annotation. Returns the image ID to use with other endpoints."""
    content_type = file.content_type or ""
    if not content_type.startswith("image/"):
        raise HTTPException(400, detail="File must be an image (image/* content-type).")

    suffix = Path(file.filename or "upload.jpg").suffix.lower()
    if suffix not in SUPPORTED_IMAGE_EXTS:
        raise HTTPException(400, detail=f"Unsupported image format: {suffix!r}")

    image_id = str(uuid.uuid4())
    dest = IMAGES_DIR / f"{image_id}{suffix}"

    with dest.open("wb") as out:
        shutil.copyfileobj(file.file, out)

    return {
        "id": image_id,
        "filename": dest.name,
        "size_bytes": dest.stat().st_size,
        "message": "Image uploaded. Open /vnc/ to annotate it in LabelMe.",
    }


@app.get("/images/{image_id}", tags=["Images"])
async def get_image(image_id: str):
    """Download an image file by ID."""
    path = _find_image(image_id)
    if not path:
        raise HTTPException(404, detail=f"Image {image_id!r} not found.")
    return FileResponse(path)


@app.delete("/images/{image_id}", tags=["Images"])
async def delete_image(image_id: str):
    """Delete an image and its annotation JSON (if any)."""
    path = _find_image(image_id)
    if not path:
        raise HTTPException(404, detail=f"Image {image_id!r} not found.")

    deleted = [str(path)]
    path.unlink()

    ann = _annotation_path(image_id)
    if ann.exists():
        ann.unlink()
        deleted.append(str(ann))

    return {"deleted": deleted}


# ── Annotations ───────────────────────────────────────────────────────────────

@app.get("/annotations", tags=["Annotations"])
async def list_annotations():
    """List all LabelMe annotation files (JSON files next to images)."""
    annotations = []
    for f in sorted(IMAGES_DIR.glob("*.json")):
        try:
            data = json.loads(f.read_text())
            shape_count = len(data.get("shapes", []))
            labels = sorted({s.get("label", "") for s in data.get("shapes", [])})
        except Exception:
            shape_count = 0
            labels = []
        annotations.append({
            "id": f.stem,
            "filename": f.name,
            "shape_count": shape_count,
            "labels": labels,
        })
    return {"annotations": annotations, "count": len(annotations)}


@app.get("/annotations/{image_id}", tags=["Annotations"])
async def get_annotation(image_id: str):
    """Get the LabelMe JSON annotation for an image."""
    ann = _annotation_path(image_id)
    if not ann.exists():
        raise HTTPException(404, detail=f"No annotation found for image {image_id!r}.")
    return JSONResponse(json.loads(ann.read_text()))


@app.post("/annotations/{image_id}", tags=["Annotations"])
async def save_annotation(image_id: str, annotation: Dict[str, Any]):
    """Programmatically save a LabelMe JSON annotation for an image."""
    if not _find_image(image_id):
        raise HTTPException(404, detail=f"Image {image_id!r} not found. Upload the image first.")
    ann = _annotation_path(image_id)
    ann.write_text(json.dumps(annotation, indent=2, ensure_ascii=False))
    return {
        "message": "Annotation saved.",
        "file": str(ann),
        "shape_count": len(annotation.get("shapes", [])),
    }


@app.delete("/annotations/{image_id}", tags=["Annotations"])
async def delete_annotation(image_id: str):
    """Delete the annotation JSON for an image."""
    ann = _annotation_path(image_id)
    if not ann.exists():
        raise HTTPException(404, detail=f"No annotation for image {image_id!r}.")
    ann.unlink()
    return {"message": "Annotation deleted.", "id": image_id}


# ── Format Conversion ─────────────────────────────────────────────────────────

@app.post("/convert/coco", tags=["Conversion"])
async def convert_to_coco(image_ids: Optional[List[str]] = None):
    """
    Export LabelMe JSON annotations to COCO format.

    - Omit `image_ids` to export all annotations.
    - Pass a list of image IDs to export specific ones.

    Handles polygons, polylines, and rectangles (bbox). Points and circles
    are included with single-point segmentation.
    """
    if image_ids is not None:
        ann_files = [
            IMAGES_DIR / f"{aid}.json"
            for aid in image_ids
            if (IMAGES_DIR / f"{aid}.json").exists()
        ]
    else:
        ann_files = sorted(IMAGES_DIR.glob("*.json"))

    if not ann_files:
        raise HTTPException(404, detail="No annotation files found to convert.")

    # Build ordered label→category_id mapping
    all_labels: List[str] = []
    for af in ann_files:
        try:
            data = json.loads(af.read_text())
            for shape in data.get("shapes", []):
                label = shape.get("label", "unknown")
                if label not in all_labels:
                    all_labels.append(label)
        except Exception:
            pass
    all_labels = sorted(all_labels)
    label_to_id = {label: i + 1 for i, label in enumerate(all_labels)}

    coco: Dict[str, Any] = {
        "info": {
            "description": "Exported from LabelMe Modal Server",
            "version": "1.0",
            "contributor": "LabelMe Modal Server",
        },
        "licenses": [],
        "categories": [
            {"id": label_to_id[lbl], "name": lbl, "supercategory": "object"}
            for lbl in all_labels
        ],
        "images": [],
        "annotations": [],
    }

    ann_id = 1
    for img_id, af in enumerate(ann_files, 1):
        try:
            data = json.loads(af.read_text())
        except Exception:
            continue

        coco["images"].append({
            "id": img_id,
            "file_name": data.get("imagePath", f"{af.stem}.jpg"),
            "width": data.get("imageWidth", 0),
            "height": data.get("imageHeight", 0),
        })

        for shape in data.get("shapes", []):
            label = shape.get("label", "unknown")
            pts = shape.get("points", [])
            shape_type = shape.get("shape_type", "polygon")

            if shape_type == "rectangle" and len(pts) == 2:
                # Rectangle → COCO bbox
                x1, y1 = pts[0]
                x2, y2 = pts[1]
                x, y = min(x1, x2), min(y1, y2)
                w, h = abs(x2 - x1), abs(y2 - y1)
                bbox = [x, y, w, h]
                area = float(w * h)
                seg = [[x, y, x + w, y, x + w, y + h, x, y + h]]
            elif pts:
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                x, y = min(xs), min(ys)
                w, h = max(xs) - x, max(ys) - y
                bbox = [x, y, w, h]
                area = float(w * h)
                flat = [coord for pt in pts for coord in pt]
                seg = [flat]
            else:
                bbox = []
                area = 0.0
                seg = []

            coco["annotations"].append({
                "id": ann_id,
                "image_id": img_id,
                "category_id": label_to_id.get(label, 1),
                "segmentation": seg,
                "area": area,
                "bbox": bbox,
                "iscrowd": 0,
                "labelme_shape_type": shape_type,
            })
            ann_id += 1

    return coco


# ── Statistics ────────────────────────────────────────────────────────────────

@app.get("/stats", tags=["System"])
async def get_stats():
    """Annotation statistics: image count, annotation coverage, label distribution."""
    images = [
        f for f in IMAGES_DIR.iterdir()
        if f.suffix.lower() in SUPPORTED_IMAGE_EXTS
    ]
    ann_files = list(IMAGES_DIR.glob("*.json"))

    total_shapes = 0
    label_counts: Dict[str, int] = {}
    shape_type_counts: Dict[str, int] = {}

    for af in ann_files:
        try:
            data = json.loads(af.read_text())
            for shape in data.get("shapes", []):
                total_shapes += 1
                label = shape.get("label", "unknown")
                stype = shape.get("shape_type", "unknown")
                label_counts[label] = label_counts.get(label, 0) + 1
                shape_type_counts[stype] = shape_type_counts.get(stype, 0) + 1
        except Exception:
            pass

    return {
        "total_images": len(images),
        "total_annotated": len(ann_files),
        "unannotated": max(0, len(images) - len(ann_files)),
        "total_shapes": total_shapes,
        "label_distribution": dict(sorted(label_counts.items(), key=lambda kv: -kv[1])),
        "shape_type_distribution": shape_type_counts,
    }
'''

# ─────────────────────────────────────────────────────────────────────────────
# Boot script — runs once at container start (before supervisord).
#
# Responsibilities:
#   1. Create /data/images directory
#   2. Start Xvfb on display :{DISPLAY_NUM} and wait for it to be ready
#   3. Write a custom noVNC index.html (auto-redirects with correct WS path)
#   4. Exec supervisord (replaces this shell process)
#
# Config files (nginx.conf, supervisord.conf) are written by serve() in Python
# before this script runs — avoids bash heredoc quoting issues.
# ─────────────────────────────────────────────────────────────────────────────
BOOT_SCRIPT = f"""#!/bin/bash
set -euo pipefail

echo "[boot] LabelMe Modal Server starting..."

# ---- Data directories ----
mkdir -p /data/images
chmod 755 /data /data/images
echo "[boot] Data directory ready: /data/images"

# ---- Start Xvfb virtual display ----
echo "[boot] Starting Xvfb on display :{DISPLAY_NUM} ({DISPLAY_WIDTH}x{DISPLAY_HEIGHT}x24)..."
Xvfb :{DISPLAY_NUM} -screen 0 {DISPLAY_WIDTH}x{DISPLAY_HEIGHT}x24 -ac +extension GLX +render -noreset &
XVFB_PID=$!

# Wait for Xvfb to create its lock file (max 15 s)
for i in $(seq 1 30); do
    if [ -e /tmp/.X{DISPLAY_NUM}-lock ]; then
        echo "[boot] Xvfb ready after ${{i}}x0.5s (PID $XVFB_PID, lock /tmp/.X{DISPLAY_NUM}-lock)"
        break
    fi
    sleep 0.5
done

if [ ! -e /tmp/.X{DISPLAY_NUM}-lock ]; then
    echo "[boot] WARNING: Xvfb lock file not found after 15 s. Continuing anyway..."
fi

# ---- Write noVNC landing page ----
# Auto-redirects to vnc.html with the correct WebSocket path for the nginx /vnc/ prefix.
# path=vnc/websockify → browser WebSocket → wss://<host>/vnc/websockify
#                     → nginx strips /vnc/ → websockify sees /websockify ✓
cat > /opt/novnc/index.html << 'HTMLEOF'
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>LabelMe — Modal Server</title>
  <meta http-equiv="refresh"
        content="0; url=vnc.html?autoconnect=true&reconnect=true&reconnect_delay=3000&resize=scale&path=vnc/websockify">
  <style>
    body {{ background: #1a1a2e; color: #eee; font-family: sans-serif;
           display: flex; align-items: center; justify-content: center;
           height: 100vh; margin: 0; flex-direction: column; gap: 12px; }}
    p {{ font-size: 1.2em; }}
    small {{ color: #aaa; }}
  </style>
</head>
<body>
  <p>⏳ Connecting to LabelMe…</p>
  <small>If not redirected automatically, <a href="vnc.html?autoconnect=true&path=vnc/websockify&resize=scale" style="color:#64f1b8">click here</a>.</small>
</body>
</html>
HTMLEOF

echo "[boot] noVNC index.html written."
echo "[boot] Boot complete. Launching supervisord..."
exec supervisord -c /tmp/supervisord.conf
"""

# ─────────────────────────────────────────────────────────────────────────────
# Image build helper — writes FastAPI app source to disk during image build.
#
# Uses the default-argument trick to capture FASTAPI_APP at definition time:
# Modal serializes the function via cloudpickle; __defaults__ (default args)
# are pickled with the function object, so `app_source` contains the string
# even when executed inside the build container.
# ─────────────────────────────────────────────────────────────────────────────
def _write_server_files(app_source: str = FASTAPI_APP) -> None:
    """Write the FastAPI app to /opt/labelme-server/ during image build."""
    import os
    os.makedirs("/opt/labelme-server", exist_ok=True)
    with open("/opt/labelme-server/labelme_api.py", "w") as f:
        f.write(app_source)
    print("[image] FastAPI app written to /opt/labelme-server/labelme_api.py")


# ─────────────────────────────────────────────────────────────────────────────
# Modal image — built once and cached by Modal.
#
# Build order:
#   1. System packages (Xvfb, x11vnc, Qt libs, nginx, supervisor, build tools)
#   2. noVNC web client (downloaded from GitHub, extracted to /opt/novnc)
#   3. pip install (labelme + Qt5 + FastAPI + websockify)
#   4. Write FastAPI app source to /opt/labelme-server/
#   5. Bake environment variables into image
# ─────────────────────────────────────────────────────────────────────────────
image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install(
        # ── Virtual framebuffer + VNC ──────────────────────────────────────
        "xvfb",
        "x11vnc",
        # ── X11 / xcb libraries required by PyQt5 pip wheel ───────────────
        # pip-installed PyQt5 bundles Qt binaries but needs system xcb libs.
        "libxcb1",
        "libxcb-xinerama0",  # required — PyQt5 crashes without this
        "libxcb-icccm4",
        "libxcb-image0",
        "libxcb-keysyms1",
        "libxcb-randr0",
        "libxcb-render-util0",
        "libxcb-xkb1",
        "libxkbcommon0",
        "libxkbcommon-x11-0",
        # ── Core X11 ──────────────────────────────────────────────────────
        "libx11-6",
        "libx11-xcb1",
        "libxext6",
        "libxrender1",
        "libxfixes3",
        "libxi6",
        "libxtst6",
        "libxrandr2",
        "libxdamage1",
        # ── Font / display ─────────────────────────────────────────────────
        "libfontconfig1",
        "libfreetype6",
        "fonts-dejavu-core",
        # ── OpenGL / graphics (Qt platform plugin deps) ────────────────────
        "libgl1",
        "libglib2.0-0",
        "libdbus-1-3",
        # ── Image processing (Pillow / labelme) ────────────────────────────
        "libjpeg-dev",
        "libpng-dev",
        "zlib1g-dev",
        # ── Process manager + web server ───────────────────────────────────
        "supervisor",
        "nginx",
        # ── Utilities ──────────────────────────────────────────────────────
        "curl",
        "wget",
        "procps",
        "net-tools",
    )
    # ── Download noVNC web client ─────────────────────────────────────────
    .run_commands(
        f"wget -qO /tmp/novnc.tar.gz "
        f"https://github.com/novnc/noVNC/archive/refs/tags/v{NOVNC_VERSION}.tar.gz",
        f"tar -xzf /tmp/novnc.tar.gz -C /opt/",
        f"mv /opt/noVNC-{NOVNC_VERSION} /opt/novnc",
        "rm /tmp/novnc.tar.gz",
        "echo '[image] noVNC installed at /opt/novnc'",
        # Confirm key files exist
        "ls /opt/novnc/vnc.html && echo '[image] noVNC vnc.html confirmed'",
    )
    # ── Python packages ───────────────────────────────────────────────────
    .pip_install(
        f"labelme=={LABELME_VERSION}",  # annotation GUI + Python library
        "PyQt5",                         # Qt5 bindings (labelme dependency)
        "fastapi",                       # REST API framework
        "uvicorn[standard]",             # ASGI server
        "python-multipart",              # required for FastAPI file uploads
        "websockify",                    # WebSocket-to-TCP bridge + noVNC server
        "Pillow",                        # image I/O (used by labelme)
        "numpy",                         # array ops (used by labelme)
    )
    # ── Write FastAPI server source ───────────────────────────────────────
    .run_function(_write_server_files)
    # ── Bake environment variables ────────────────────────────────────────
    .env({
        "DISPLAY": f":{DISPLAY_NUM}",
        "QT_QPA_PLATFORM": "xcb",
        "QT_QPA_FONTDIR": "/usr/share/fonts",
        "HOME": "/root",
        "LABELME_DATA": "/data",
    })
)

# ─────────────────────────────────────────────────────────────────────────────
# Optional: Modal Volume for data persistence across cold starts.
#
# Uncomment these lines and add `volumes={"/data": data_volume}` to
# @app.function() below to persist uploaded images and annotations.
# ─────────────────────────────────────────────────────────────────────────────
# data_volume = modal.Volume.from_name("labelme-data", create_if_missing=True)

app = modal.App("labelme-server", image=image)


@app.function(
    timeout=60 * 60,        # 1-hour hard limit per container invocation
    scaledown_window=300,   # keep container warm 5 min after last request
    cpu=2,                  # LabelMe is lighter than CVAT — 2 CPUs is sufficient
    memory=4096,            # 4 GB — Qt GUI + Python runtime + noVNC
    max_containers=1,       # single container (shared display and /data)
    # volumes={"/data": data_volume},  # uncomment for persistent storage
)
@modal.concurrent(max_inputs=50)
@modal.web_server(port=8080, startup_timeout=300)
def serve():
    """
    Container entry point.

    Writes config files to /tmp, launches the boot script (which starts Xvfb,
    writes the noVNC index.html, then execs supervisord), then polls port 8080
    until nginx is listening. Returns once the port is reachable — Modal proxies
    all subsequent HTTP/WebSocket traffic to port 8080.
    """
    import os
    import socket
    import subprocess
    import time

    # Write config files from Python — avoids bash heredoc quoting issues.
    with open("/tmp/nginx.conf", "w") as f:
        f.write(NGINX_CONF)

    with open("/tmp/supervisord.conf", "w") as f:
        f.write(SUPERVISORD_CONF)

    with open("/tmp/labelme_boot.sh", "w") as f:
        f.write(BOOT_SCRIPT)
    os.chmod("/tmp/labelme_boot.sh", 0o755)

    print("[serve] Config files written. Launching boot script...")
    subprocess.Popen(["bash", "/tmp/labelme_boot.sh"])

    # Poll until nginx is listening on port 8080.
    # Nginx starts last (supervisord priority 50) — port 8080 reachable
    # means the full stack is up: Xvfb → LabelMe → x11vnc → websockify → FastAPI → nginx.
    print("[serve] Waiting for port 8080 (timeout ~180 s)...")
    for i in range(180):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.5)
            try:
                s.connect(("127.0.0.1", 8080))
                print(f"[serve] ✓ Port 8080 reachable after {i}s")
                break
            except OSError:
                pass
        if i > 0 and i % 30 == 0:
            print(f"[serve] Still waiting... {i}s elapsed")
        time.sleep(1)
    else:
        raise RuntimeError(
            "LabelMe failed to bind port 8080 within 180 s. "
            "Check the modal serve log above for boot errors."
        )

    # HTTP-level diagnostic — confirms nginx returns responses (not just TCP ACK).
    curl = subprocess.run(
        ["curl", "-sv", "--max-time", "10", "http://127.0.0.1:8080/"],
        capture_output=True,
        text=True,
    )
    print("[curl-diag] stdout:", curl.stdout[:500])
    print("[curl-diag] stderr:", curl.stderr[:1000])

    print("[serve] Handing off to Modal proxy → port 8080")
    # serve() returns here. Modal proxies all incoming HTTP/WS traffic to 8080.
    # supervisord keeps LabelMe, x11vnc, websockify, FastAPI, and nginx alive.
