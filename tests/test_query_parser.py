from api.query_parser import parse_query, _parse_seconds


def test_camera_filter_extracted_and_text_stripped():
    parsed = parse_query("person in red shirt camera:gate-north")
    assert parsed["camera_id"] == "gate-north"
    assert parsed["text"] == "person in red shirt"


def test_object_filter_is_lowercased():
    parsed = parse_query("delivery truck object:TRUCK")
    assert parsed["object_label"] == "truck"
    assert parsed["text"] == "delivery truck"


def test_time_filters_plain_seconds_and_clock_formats():
    assert parse_query("x after:90")["start_ts"] == 90.0
    assert parse_query("x after:1:30")["start_ts"] == 90.0
    assert parse_query("x after:0:01:30")["start_ts"] == 90.0
    assert parse_query("x before:5:00")["end_ts"] == 300.0


def test_invalid_time_expression_returns_none():
    parsed = parse_query("x after:abc before:1:xx")
    assert parsed["start_ts"] is None
    assert parsed["end_ts"] is None
    assert _parse_seconds("abc") is None
    assert _parse_seconds("1:xx") is None


def test_quoted_filter_values():
    parsed = parse_query('man in hat camera:"north gate"')
    assert parsed["camera_id"] == "north gate"
    assert parsed["text"] == "man in hat"


def test_plain_query_passthrough_no_filters():
    parsed = parse_query("a dog running through a park")
    assert parsed["text"] == "a dog running through a park"
    assert parsed["camera_id"] is None
    assert parsed["object_label"] is None
    assert parsed["start_ts"] is None
    assert parsed["end_ts"] is None


def test_filter_only_query_leaves_empty_text():
    parsed = parse_query("camera:gate-1 object:person")
    assert parsed["text"] == ""
    assert parsed["camera_id"] == "gate-1"
    assert parsed["object_label"] == "person"


def test_combined_filters_all_extracted():
    parsed = parse_query("person in red shirt camera:gate-north object:person after:1:30 before:300")
    assert parsed == {
        "text": "person in red shirt",
        "camera_id": "gate-north",
        "object_label": "person",
        "start_ts": 90.0,
        "end_ts": 300.0,
    }
