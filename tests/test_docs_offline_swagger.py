"""24.1 `/docs` 人工签收补强：Swagger UI 静态资源本地 vendor，离线可用、不引 CDN。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "web" / "vendor"


def test_docs_page_references_only_local_assets(client_factory):
    r = client_factory().get("/docs")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/html")
    html = r.text
    assert 'src="/vendor/swagger-ui-bundle.js"' in html
    assert 'href="/vendor/swagger-ui.css"' in html
    assert 'href="/vendor/swagger-ui-favicon.png"' in html
    assert "cdn.jsdelivr.net" not in html
    assert "https://" not in html
    assert "http://" not in html


def test_swagger_vendor_assets_and_licenses_present():
    bundle = VENDOR / "swagger-ui-bundle.js"
    css = VENDOR / "swagger-ui.css"
    assert bundle.is_file() and bundle.stat().st_size > 1_000_000
    assert css.is_file() and css.stat().st_size > 100_000
    assert "SwaggerUIBundle" in bundle.read_text(encoding="utf-8", errors="ignore")
    assert ".swagger-ui" in css.read_text(encoding="utf-8", errors="ignore")
    assert "Apache License" in (VENDOR / "SWAGGER_UI_LICENSE.txt").read_text(
        encoding="utf-8")
    assert "swagger-ui-dist 5.36.0" in (VENDOR / "SWAGGER_UI_VERSION.txt").read_text(
        encoding="utf-8")


def test_swagger_vendor_assets_served_with_media_types(client_factory):
    c = client_factory()
    js = c.get("/vendor/swagger-ui-bundle.js")
    assert js.status_code == 200
    assert "application/javascript" in js.headers["content-type"]
    css = c.get("/vendor/swagger-ui.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    icon = c.get("/vendor/swagger-ui-favicon.png")
    assert icon.status_code == 200
    assert "image/png" in icon.headers["content-type"]


def test_cdn_backed_redoc_page_not_exposed(client_factory):
    assert client_factory().get("/redoc").status_code == 404


def test_docs_page_not_part_of_openapi_paths():
    from server.main import app

    schema = app.openapi()
    assert "/docs" not in schema["paths"]
    assert "/redoc" not in schema["paths"]
