"""v0.66 沙箱/部署资产静态门禁（spec: sandbox-deployment-gates-v0.66）。"""
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_sandbox_base_has_kb_dependencies():
    text = (ROOT / "sandbox" / "requirements.base.txt").read_text(
        encoding="utf-8")
    for line in ("numpy==2.5.5", "fastembed==0.10.0",
                 "onnxruntime==1.32.0"):
        assert line in text


def test_sandbox_compose_mounts_kb_readonly_and_sets_dirs():
    text = (ROOT / "docker" / "docker-compose.sandbox.yml").read_text(
        encoding="utf-8")
    assert "../kb:/kb:ro" in text
    for name in ("KB_COMMON_DIR", "KB_HR_DIR", "KB_FINANCE_DIR",
                 "EMBED_CACHE_DIR"):
        assert name in text


def test_sandbox_dockerfile_preloads_embedding_model():
    text = (ROOT / "sandbox" / "Dockerfile").read_text(encoding="utf-8")
    assert "SANDBOX_EMBED_MODEL" in text
    assert "SANDBOX_HF_ENDPOINT" in text
    assert "HF_ENDPOINT=" in text
    assert "/opt/fastembed-cache" in text
    assert "HF_HUB_OFFLINE=1" in text


def test_kb_packs_declare_sandbox_modules():
    for pack in ("core-knowledge", "kb-demo", "kb-finance-demo"):
        text = (ROOT / "packs" / pack / "pack.yaml").read_text(
            encoding="utf-8")
        assert "numpy" in text
        assert "fastembed" in text
