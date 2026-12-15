"""Identifier step (no network, no model): CIN / LLPIN decoding, entity-type conflict, PAN and state from a GSTIN."""
import pytest

from backend.app.utils.identifiers import decode_cin, entity_type_conflict, gst_state, pan_from_gstin


@pytest.mark.parametrize("cin,listed,state,gst,typ", [
    ("U32109TN2008FTC120482", "U", "Tamil Nadu", "33", "FTC"),
    ("L32101UP1993PLC066581", "L", "Uttar Pradesh", "09", "PLC"),
    ("U74999DL2016PTC347091", "U", "Delhi", "07", "PTC"),
])
def test_decode_cin(cin, listed, state, gst, typ):
    d = decode_cin(cin)
    assert d["valid"] and d["kind"] == "CIN" and (d["listed"], d["state_name"], d["gst_state_code"], d["type"]) == (listed, state, gst, typ)
    assert d["year"] == int(cin[8:12]) and d["nic_code"] == cin[1:6] and d["reg_no"] == cin[-6:]


def test_decode_llpin_and_invalid():
    assert decode_cin("aab-1234") | {} == decode_cin("AAB-1234") and decode_cin("AAB-1234")["type"] == "LLP"
    assert decode_cin("AAB1234")["kind"] == "LLPIN"
    assert not decode_cin("U32109TN2008FTC12048")["valid"] and not decode_cin("")["valid"]


def test_entity_type_conflict_is_a_note_only():
    assert "conflict" in entity_type_conflict("Acme Pvt. Ltd.", decode_cin("L32101UP1993PLC066581")).lower()
    assert "conflict" in entity_type_conflict("Acme Limited", decode_cin("U74999DL2016PTC347091")).lower()
    assert entity_type_conflict("Acme Private Limited", decode_cin("U74999DL2016PTC347091")) is None
    assert entity_type_conflict("Acme Pvt Ltd", decode_cin("U32109TN2008FTC120482")) is None  # FTC is a private company
    assert entity_type_conflict("Acme Limited", decode_cin("L32101UP1993PLC066581")) is None
    assert entity_type_conflict("Acme", decode_cin("bad")) is None


def test_pan_and_state_from_gstin():
    assert pan_from_gstin("33aaccx1234a1zb") == "AACCX1234A" and gst_state("33AACCX1234A1ZB") == "33"
