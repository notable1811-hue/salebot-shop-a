from app import worker


def test_post_id_from_comment_conversation(monkeypatch):
    """Khách vào từ bình luận reel (không bấm quảng cáo): vẫn lấy được mã bài để nhận diện sản phẩm."""
    monkeypatch.setattr(worker.db, "one", lambda *a, **k: None)
    d = {
        "customers": [{"ad_clicks": []}],
        "activities": [{"attachments": {"ids": ["1322197566263298"],
                                        "target": {"id": "1322197566263298",
                                                   "url": "https://www.facebook.com/reel/1322197566263298/"}}}],
        "messages": [{"message": "<div>Bạn đang phản hồi bình luận (<a href='https://facebook.com/reel/"
                                 "999888777666555/?comment_id=1823799372203080'>Link</a>)</div>",
                      "message_tags": [{"link": "https://facebook.com/reel/999888777666555/?comment_id=1"}]}],
    }
    _, posts = worker._ids(d, [])
    assert "1322197566263298" in posts and "999888777666555" in posts
    assert "1823799372203080" not in posts  # mã bình luận không phải mã bài


def test_post_id_from_ad_click_still_works(monkeypatch):
    monkeypatch.setattr(worker.db, "one", lambda *a, **k: None)
    d = {"customers": [{"ad_clicks": [{"ad_id": "1", "post_id": "785078868027500_122105124981053383"}]}]}
    ads, posts = worker._ids(d, [])
    assert ads == ["1"] and "122105124981053383" in posts


def test_only_newest_ad_click_counts(monkeypatch):
    """Review 7/12 (Araxys): lần bấm 14/05 là bài AK274, lần mới nhất là AK278 chưa khai báo → không được
    lấy AK274."""
    monkeypatch.setattr(worker.db, "one", lambda *a, **k: None)
    d = {"customers": [{"ad_clicks": [
        {"ad_id": "120245946491870468", "post_id": "395850163602493_122213988590324519",
         "inserted_at": "2026-05-14T01:48:11"},
        {"ad_id": "120253463123860584", "post_id": "395850163602493_122244293606324519",
         "inserted_at": "2026-12-07T03:50:15"},
        {"ad_id": "120249885240430468", "post_id": "395850163602493_122228303276324519",
         "inserted_at": "2026-08-02T07:30:55"}]}]}
    ads, posts = worker._ids(d, [])
    assert ads == ["120253463123860584"]
    assert "122244293606324519" in posts and "122213988590324519" not in posts
