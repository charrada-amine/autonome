import logging
from pathlib import Path
from typing import Any, Dict

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .clean_dxf import (
    CleaningConfig,
    load_cleaning_config,
    process_file,
)


logger = logging.getLogger(__name__)


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DATA_IN = DATA_DIR / "in"
DATA_OUT = DATA_DIR / "out"
DATA_REPORTS = DATA_DIR / "reports"
CONFIG_PATH = BASE_DIR / "config.yaml"

for directory in (DATA_IN, DATA_OUT, DATA_REPORTS):
    directory.mkdir(parents=True, exist_ok=True)


app = FastAPI(title="Autonome DXF Cleaner API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/healthz")
async def healthz() -> Dict[str, bool]:
    return {"ok": True}


def _ensure_dxf_filename(filename: str) -> Path:
    lower = filename.lower()
    if not lower.endswith(".dxf"):
        raise HTTPException(status_code=400, detail="File must be a .dxf")
    sanitized = Path(filename).name
    return DATA_IN / sanitized


@app.post("/clean")
async def clean(file: UploadFile = File(...)) -> JSONResponse:
    input_path = _ensure_dxf_filename(file.filename or "input.dxf")
    content = await file.read()
    input_path.write_bytes(content)
    logger.info("Received upload %s (%d bytes)", input_path.name, len(content))

    output_path = DATA_OUT / input_path.name
    report_path = DATA_REPORTS / f"{input_path.stem}.json"

    config: CleaningConfig = load_cleaning_config(CONFIG_PATH)
    summary: Dict[str, Any] = process_file(
        input_path=input_path,
        output_path=output_path,
        report_path=report_path,
        config=config,
    )

    # Gérer le cas où le traitement a échoué (output est None)
    output_value = summary.get("output")
    if output_value is None or "error" in summary:
        error_msg = summary.get("error", "Unknown error")
        logger.error("Processing failed for %s: %s", input_path.name, error_msg)
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error": error_msg,
                "report": summary,
            },
        )

    download_name = Path(output_value).name
    response_payload = {
        "ok": True,
        "report": summary,
        "download_url": f"/download/{download_name}",
    }
    logger.info("Processed %s -> %s", input_path.name, download_name)
    return JSONResponse(response_payload)


@app.get("/download/{filename}")
async def download(filename: str) -> FileResponse:
    target = DATA_OUT / filename
    if not target.exists():
        raise HTTPException(status_code=404, detail="File not found")
    return FileResponse(
        path=target,
        filename=filename,
        media_type="application/dxf",
    )


# Servir les fichiers statiques du frontend (si disponibles)
# Cette route doit être définie EN DERNIER pour ne pas intercepter les routes API
STATIC_DIR = BASE_DIR / "app" / "static"

if STATIC_DIR.exists():
    # Servir tous les fichiers statiques (assets CSS, JS, images, etc.)
    # Vite génère les fichiers dans dist/ avec assets/, vite.svg, etc.
    app.mount("/assets", StaticFiles(directory=STATIC_DIR / "assets"), name="assets")
    
    # Servir les autres fichiers statiques (comme vite.svg, favicon, etc.)
    # On utilise un chemin qui ne conflit pas avec les routes API
    @app.get("/vite.svg")
    async def serve_vite_svg():
        vite_svg = STATIC_DIR / "vite.svg"
        if vite_svg.exists():
            return FileResponse(vite_svg, media_type="image/svg+xml")
        raise HTTPException(status_code=404)
    
    # Servir index.html pour toutes les routes non-API
    from fastapi.responses import HTMLResponse
    
    @app.get("/", response_class=HTMLResponse)
    async def serve_index():
        """Servir index.html pour la route racine"""
        index_path = STATIC_DIR / "index.html"
        if index_path.exists():
            return HTMLResponse(content=index_path.read_text())
        raise HTTPException(status_code=404, detail="Frontend not found")
    
    @app.get("/{full_path:path}", response_class=HTMLResponse)
    async def serve_frontend(full_path: str):
        """Servir index.html pour toutes les autres routes (SPA routing)"""
        # Ignorer les routes API et les fichiers statiques
        # Les routes POST comme /clean sont automatiquement ignorées (c'est GET uniquement)
        if full_path.startswith(("api/", "assets/", "static/", "download/", "docs/", "openapi.json")):
            raise HTTPException(status_code=404, detail="Not found")
        
        # Vérifier que ce n'est pas une route API connue (GET)
        if full_path in ("healthz", "vite.svg"):
            raise HTTPException(status_code=404, detail="Not found")
        
        # Servir index.html pour toutes les autres routes (SPA routing)
        index_path = STATIC_DIR / "index.html"
        if index_path.exists():
            return HTMLResponse(content=index_path.read_text())
        raise HTTPException(status_code=404, detail="Frontend not found")
