import pytest
import desktop.pdfnav as mod

CASES = [
    ("pdf_page_index", (1,)),
    ("pdf_zoom_anchor", (1,)),
    ("pdf_search_all", (1,)),
    ("pdf_annot_save", (1,)),
    ("pdf_spread_order", (1,)),
    ("pdf_scroll_sync", (1,)),
    ("load_pdfnav", (1,)),
    ("build_pdfnav", (1,)),
    ("render_pdfnav", (1,)),
    ("validate_pdfnav", (1,)),
    ("metrics_pdfnav", (1,)),
    ("audit_pdfnav", (1,)),
    ("fallback_pdfnav", (1,)),
    ("determinism_pdfnav", (1,)),
    ("replay_pdfnav", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
