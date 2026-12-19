from scripts.send_telegram import chunks


def test_short_text_one_chunk():
    assert chunks("a\nb\n") == ["a\nb"]


def test_splits_on_lines_under_limit():
    text = "".join(f"dòng {i}\n" for i in range(100))
    parts = chunks(text, limit=50)
    assert all(len(p) <= 50 for p in parts)
    assert "".join(p + "\n" for p in parts) == text


def test_very_long_line_hard_cut():
    parts = chunks("x" * 120, limit=50)
    assert [len(p) for p in parts] == [50, 50, 20]
