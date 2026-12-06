"""存储型 XSS 回归：渲染型后缀拒收 + 流式响应强制下载（GitCode issue #1 / H-3）。"""
import io

import pytest

from tests.conftest import make_upload


def _legacy_node(app, filename: str, content: bytes) -> int:
    """构造 1.0/1.1 存量节点：save_path 为带原扩展名的物理路径（非 blob）。"""
    from app.extensions import db
    from app.models.file_node import FileNode
    from app.models.user import User
    from app.services import storage_service

    with app.app_context():
        user = db.session.query(User).filter_by(username="admin").first()
        legacy_dir = storage_service.storage_root() / "legacy"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        path = legacy_dir / filename
        path.write_bytes(content)
        node = FileNode(
            user_id=user.id,
            file_name=filename,
            file_suffix=filename.rsplit(".", 1)[-1].lower(),
            file_size=len(content),
            save_path=str(path),
            is_folder=False,
            status="normal",
        )
        db.session.add(node)
        db.session.commit()
        return node.id


@pytest.mark.parametrize(
    "suffix", ["html", "htm", "xhtml", "xht", "shtml", "svg", "svgz", "mhtml", "mht"]
)
def test_upload_renderable_extension_rejected(client, user_headers, suffix):
    r = client.post(
        "/api/file/upload",
        headers=user_headers,
        data={"files": make_upload(b"<script>alert(1)</script>", f"evil.{suffix}")},
    )
    assert r.status_code == 200
    data = r.get_json()["data"]
    assert data["success"] == []
    assert "禁止上传" in data["failed"][0]["msg"]


def test_stream_png_inline_with_nosniff(client, user_headers):
    png = b"\x89PNG\r\n\x1a\n" + b"payload" * 8
    r = client.post(
        "/api/file/upload",
        headers=user_headers,
        data={"files": (io.BytesIO(png), "photo.png")},
    )
    file_id = r.get_json()["data"]["success"][0]["id"]

    r = client.get(f"/api/plugin/file/stream?id={file_id}", headers=user_headers)
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("image/png")
    assert "attachment" not in (r.headers.get("Content-Disposition") or "")
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_legacy_html_stream_forced_download(client, admin_headers, app):
    file_id = _legacy_node(app, "legacy-evil.html", b"<html><script>alert(1)</script></html>")

    r = client.get(f"/api/plugin/file/stream?id={file_id}", headers=admin_headers)
    assert r.status_code == 200
    assert r.headers["Content-Type"] == "application/octet-stream"
    assert "attachment" in r.headers["Content-Disposition"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "sandbox" in r.headers["Content-Security-Policy"]


def test_legacy_html_share_stream_forced_download(client, admin_headers, app):
    file_id = _legacy_node(app, "shared-evil.html", b"<html><script>alert(2)</script></html>")

    r = client.post("/api/share/create", headers=admin_headers,
                    json={"file_id": file_id, "expire_days": 7})
    code = r.get_json()["data"]["share_code"]

    info = client.get(f"/api/share/info?code={code}").get_json()["data"]
    token = info["token"]
    assert token

    r = client.get(f"/api/plugin/file/stream?code={code}&token={token}")
    assert r.status_code == 200
    assert r.headers["Content-Type"] == "application/octet-stream"
    assert "attachment" in r.headers["Content-Disposition"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_legacy_pdf_stream_inline(client, admin_headers, app):
    file_id = _legacy_node(app, "manual.pdf", b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n")

    r = client.get(f"/api/plugin/file/stream?id={file_id}", headers=admin_headers)
    assert r.status_code == 200
    assert r.headers["Content-Type"] == "application/pdf"
    assert "attachment" not in (r.headers.get("Content-Disposition") or "")


def test_download_endpoint_nosniff(client, admin_headers, app):
    file_id = _legacy_node(app, "report.html", b"<html>report</html>")

    r = client.get(f"/api/file/download?id={file_id}", headers=admin_headers)
    assert r.status_code == 200
    assert "attachment" in r.headers["Content-Disposition"]
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_security_headers_on_api_responses(client):
    """批次 2：后端直连场景也下发统一安全响应头（含错误响应）。"""
    for resp in (client.get("/api/ping"), client.get("/api/not-exist")):
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"
        assert resp.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert "default-src 'self'" in resp.headers["Content-Security-Policy"]
