from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
import structlog

logger = structlog.get_logger()

# Initialize Jinja2 templates
templates = Jinja2Templates(directory="src/rdi_agent/templates")

router = APIRouter()


@router.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    """Main dashboard page."""
    return templates.TemplateResponse("dashboard.html", {"request": request})


@router.get("/descriptors", response_class=HTMLResponse)
async def descriptors_page(request: Request):
    """Descriptors management page."""
    return templates.TemplateResponse("descriptors.html", {"request": request})