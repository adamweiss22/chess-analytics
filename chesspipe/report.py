"""Render gold tables into a single self-contained HTML report."""
import json

from . import config

TEMPLATE = (config.ROOT / "chesspipe" / "report_template.html")


def render(data=None):
    if data is None:
        data = json.loads((config.GOLD / "report_data.json").read_text())
    html = TEMPLATE.read_text().replace(
        "__DATA__", json.dumps(data).replace("</", "<\\/"))
    config.REPORT.write_text(html)
    print(f"[report] {config.REPORT}")


if __name__ == "__main__":
    render()
