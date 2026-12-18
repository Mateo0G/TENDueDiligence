"""The executive summary reads the sections' prose, not their table bodies."""
from app import pipeline


def test_summary_input_drops_table_bodies():
    blocks = [{"type": "paragraph", "text": "Cash was $200,000."},
              {"type": "table", "caption": "Cap table", "headers": ["Holder", "Shares"],
               "rows": [["A", "10"], ["B", "20"]]}]
    full = pipeline.render_blocks_as_text(blocks)
    short = pipeline.render_blocks_as_text(blocks, tables=False)
    assert "A | 10" in full and "A | 10" not in short
    assert "Cash was $200,000." in short and "[Table: Cap table -- columns: Holder, Shares; 2 rows]" in short
