#!/usr/bin/env python3
"""Build paysplit-api-docs.pdf from paysplit-api-docs.md using pandoc and Chrome."""

from pathlib import Path
import subprocess
import tempfile

DOCS_DIR = Path(__file__).resolve().parent
MD_FILE = DOCS_DIR / "paysplit-api-docs.md"
CSS_FILE = DOCS_DIR / "style.css"
PDF_FILE = DOCS_DIR / "paysplit-api-docs.pdf"


def build_pdf() -> None:
    """Convert Markdown documentation to a styled PDF."""
    with tempfile.NamedTemporaryFile(suffix=".html", delete=False) as tmp_html:
        html_path = Path(tmp_html.name)

    try:
        subprocess.run(
            [
                "pandoc",
                str(MD_FILE),
                "--from",
                "gfm",
                "--to",
                "html5",
                "--standalone",
                "--embed-resources",
                "--css",
                str(CSS_FILE),
                "--metadata",
                "pagetitle=PaySplit API Documentation",
                "-o",
                str(html_path),
            ],
            check=True,
        )

        subprocess.run(
            [
                "google-chrome",
                "--headless",
                "--disable-gpu",
                "--no-pdf-header-footer",
                f"--print-to-pdf={PDF_FILE}",
                html_path.as_uri(),
            ],
            check=True,
        )
    finally:
        html_path.unlink(missing_ok=True)


if __name__ == "__main__":
    build_pdf()
    print(f"Generated {PDF_FILE}")
