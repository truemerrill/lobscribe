"""lobscribe — adversarial author/editor drafting for Markdown, LaTeX, and Outline.

Two roles alternate on one document. The reviewer reads and criticises but cannot
change it; the writer revises but cannot review its own work. A spec declared once
in `lobscribe.toml` tells both roles what shape the document must take, and is
enforced mechanically between rounds, so approval requires both a satisfied
reviewer and a document that actually validates.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
