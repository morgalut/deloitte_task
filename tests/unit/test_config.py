from airport_intel.config import Settings


def test_the_page_may_have_several_addresses():
    s = Settings(_env_file=None, frontend_origin="https://a.web.app, https://a.firebaseapp.com/")
    assert s.frontend_origins == ["https://a.web.app", "https://a.firebaseapp.com"]
