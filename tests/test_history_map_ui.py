from pathlib import Path


def test_history_preview_uses_amap_and_canvas_fallback():
    source = (Path(__file__).parents[1] / "web" / "app.js").read_text(encoding="utf-8")
    html = (Path(__file__).parents[1] / "web" / "index.html").read_text(encoding="utf-8")
    assert "drawAmapHistory" in source
    assert "historyMap" in html
    assert "showHistoryCanvas" in source


def test_history_runs_fills_history_list_height_without_bottom_gap():
    html = (Path(__file__).parents[1] / "web" / "index.html").read_text(encoding="utf-8")
    layout_start = html.index(".history-layout {")
    layout_block = html[layout_start:html.index("}", layout_start)]
    assert "min-height: 540px;" in layout_block
    assert ".history-list {" in html
    assert ".history-list #historyRuns {" in html
    block_start = html.index(".history-list #historyRuns {")
    block = html[block_start:html.index("}", block_start)]
    assert "flex: 1 1 0;" in block
    assert "max-height: none;" in block
