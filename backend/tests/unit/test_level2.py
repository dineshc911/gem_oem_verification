from backend.app.services import level2_reassess as l2


def test_compact_keeps_every_section_and_shortens_long_lists():
    rec = {"data": {"company": {"cin": "X"}, "gst": [{"i": n} for n in range(5000)], "empty": None, "legal": [], "text": "a" * 2000}}
    text, st = l2.compact_record(rec)
    assert '"company"' in text and '"gst"' in text and '"empty"' not in text and "_omitted" in text
    assert st["sent_chars"] <= l2.BUDGET_CHARS and st["shortened"]


def test_level2_fills_only_missing_rows_and_keeps_level1_results():
    def row(i, status, earned, w=10, **k):
        return {"id": i, "label": i.upper(), "status": status, "earned": earned, "weight": w, "citations": [], **k}
    p1 = {"score": 10.0, "band": "b", "flags": [], "sections": [{"id": "s", "title": "S", "max": 30, "score": 10, "items": [
        row("a", "verified", 10, source="web"), row("b", "not_verified", 0), row("c", "not_checked", 0)]}]}
    p2 = {"score": 50.0, "band": "b2", "flags": [], "sections": [{"id": "s", "title": "S", "max": 30, "score": 25, "items": [
        row("a", "partial", 5, source="registry"), row("b", "verified", 10, value="X", source="registry"), row("c", "not_checked", 0)]}]}
    merged, filled = l2.merge_gaps(p1, p2)
    items = {i["id"]: i for i in merged["sections"][0]["items"]}
    assert filled == {"b"} and items["a"]["source"] == "web" and items["a"]["earned"] == 10 and items["b"]["status"] == "verified"
    c = l2.compare(p1, merged, 1, 2, filled)
    assert [r["id"] for r in c["added"]] == ["b"] and [r["id"] for r in c["still_missing"]] == ["c"] and c["kept"] == 1
    assert c["delta"] > 0 and c["level1"]["revision"] == 1 and c["level2"]["revision"] == 2


